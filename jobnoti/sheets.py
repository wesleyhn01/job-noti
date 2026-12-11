"""Google Sheets output (delivery: sheet): every new matching posting becomes a row of the `Jobs` tab.

Auth is a Google service account (free): its JSON key comes from GOOGLE_SERVICE_ACCOUNT_JSON and the
sheet must be shared with the account's e-mail as Editor. Only the Sheets API v4 REST endpoints are
used, through `requests`; google-auth only turns the key into an access token.

Column ownership (no write races): GitHub Actions appends rows (A-M) and writes `notified` (T); the
Claude rating task writes only N-S. See README, "Jobs sheet and resume ratings".
"""
from __future__ import annotations

import json
import os
import time
from datetime import timedelta
from urllib.parse import quote

import requests

from . import dates
from .notify import WORKPLACE_LABEL, Notification, NotifyError

API = "https://sheets.googleapis.com/v4/spreadsheets"
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
CELL_MAX = 50000  # characters per cell (Google's limit)

JOBS_TAB = "Jobs"
RESUMES_TAB = "Resumes"
ARCHIVE_TAB = "Archive"
SETTINGS_TAB = "Settings"
JOBS_HEADERS = ["job_key", "found_at", "posted", "company", "title", "url", "location", "workplace", "salary",
                "requirements", "profiles", "category", "description", "rating_status", "best_resume",
                "best_score", "all_scores", "why", "rated_at", "notified"]
# You fill name..preferences; Actions writes discord_thread_id; the Claude task writes the summary columns.
RESUMES_HEADERS = ["name", "discord_user_id", "profiles", "resume_url", "active", "preferences",
                   "discord_thread_id", "summary", "summary_updated"]
SETTINGS_HEADERS = ["setting", "value"]
TABS = {JOBS_TAB: JOBS_HEADERS, RESUMES_TAB: RESUMES_HEADERS, SETTINGS_TAB: SETTINGS_HEADERS}


def sheet_configured(environ) -> bool:
    """A sheet id and a key (GOOGLE_SERVICE_ACCOUNT_JSON, or an existing GOOGLE_SERVICE_ACCOUNT_FILE) are set."""
    if not (environ.get("JOB_SHEET_ID") or "").strip():
        return False
    path = (environ.get("GOOGLE_SERVICE_ACCOUNT_FILE") or "").strip()
    return bool((environ.get("GOOGLE_SERVICE_ACCOUNT_JSON") or "").strip() or (path and os.path.exists(path)))


def col_letter(index: int) -> str:
    """0 -> A, 19 -> T, 26 -> AA."""
    s, n = "", index + 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _cell(v) -> str:
    s = "" if v is None else str(v)
    return s if len(s) <= CELL_MAX else s[:CELL_MAX - 1] + "…"


def job_row(n: Notification) -> list[str]:
    """One `Jobs` row (columns A-M; the rating and notified columns start blank)."""
    location = n.location or ""
    if n.also:
        location += " · also in: " + "; ".join(loc or url for loc, url in n.also)
    return [_cell(v) for v in (
        n.job_key or n.url, n.found_iso, n.posted_iso or n.posted, n.company, n.title, n.url, location,
        WORKPLACE_LABEL.get(n.workplace or "", ""), n.salary or "", n.requirements, ", ".join(n.profiles),
        n.category, n.description,
    )]


class SheetClient:
    """Minimal Sheets API v4 client. Errors raise NotifyError (permanent for a 4xx other than 429, as
    for Discord), so the runner's outbox retries apply unchanged. Never logs the key or the token."""

    def __init__(self, sheet_id: str, credentials_info: dict | None = None, session=None, token=None,
                 sleep=time.sleep, max_tries: int = 6):
        if not sheet_id:
            raise NotifyError("JOB_SHEET_ID is not set")
        self.sheet_id = sheet_id
        self.session = session or requests.Session()
        self.sleep = sleep
        self.max_tries = max_tries
        self._token_fn = token  # tests: a callable returning a token
        self._creds = None
        if token is None:
            if not credentials_info:
                raise NotifyError("GOOGLE_SERVICE_ACCOUNT_JSON is not set")
            try:
                from google.oauth2 import service_account
                self._creds = service_account.Credentials.from_service_account_info(credentials_info, scopes=SCOPES)
            except ImportError:
                raise NotifyError("google-auth is not installed (pip install -r requirements.txt)") from None
            except Exception as e:  # malformed key: say what kind, never its content
                raise NotifyError(f"GOOGLE_SERVICE_ACCOUNT_JSON is not a usable service account key ({type(e).__name__})") from None

    @classmethod
    def from_env(cls, environ) -> "SheetClient":
        """The key comes from GOOGLE_SERVICE_ACCOUNT_JSON (the whole key file's text, as a GitHub secret) or
        GOOGLE_SERVICE_ACCOUNT_FILE (a path to the key file, e.g. a Docker secret); the text wins."""
        raw = (environ.get("GOOGLE_SERVICE_ACCOUNT_JSON") or "").strip()
        sheet_id = (environ.get("JOB_SHEET_ID") or "").strip()
        path = (environ.get("GOOGLE_SERVICE_ACCOUNT_FILE") or "").strip()
        if not raw and path and os.path.exists(path):  # compose always sets the path; the file is optional
            try:
                with open(path, encoding="utf-8") as f:
                    raw = f.read().strip()
            except OSError as e:
                raise NotifyError(f"GOOGLE_SERVICE_ACCOUNT_FILE cannot be read ({type(e).__name__}: {path})") from None
        if not raw:
            raise NotifyError("GOOGLE_SERVICE_ACCOUNT_JSON is not set, and no key file at GOOGLE_SERVICE_ACCOUNT_FILE"
                              + (f" ({path})" if path else ""))
        try:
            info = json.loads(raw)
        except ValueError:
            raise NotifyError("GOOGLE_SERVICE_ACCOUNT_JSON is not valid JSON (paste the whole key file)") from None
        return cls(sheet_id, info)

    @property
    def email(self) -> str:
        return getattr(self._creds, "service_account_email", "") if self._creds else ""

    def _token(self) -> str:
        if self._token_fn:
            return self._token_fn()
        if not self._creds.valid:
            from google.auth.transport.requests import Request
            try:
                self._creds.refresh(Request())
            except Exception as e:
                raise NotifyError(f"Google sign-in with the service account failed ({type(e).__name__})") from None
        return self._creds.token

    def request(self, method: str, path: str, params: dict | None = None, body: dict | None = None) -> dict:
        url = f"{API}/{self.sheet_id}{path}"
        for attempt in range(self.max_tries):
            try:
                resp = self.session.request(method, url, params=params, json=body, timeout=60,
                                            headers={"Authorization": f"Bearer {self._token()}"})
            except requests.RequestException as e:
                if attempt + 1 >= self.max_tries:
                    raise NotifyError(f"Google Sheets request failed ({type(e).__name__})") from None
                self.sleep(2 ** attempt)
                continue
            if resp.status_code == 429 or resp.status_code >= 500:
                if attempt + 1 >= self.max_tries:
                    break
                try:
                    wait = float(resp.headers.get("Retry-After") or 0)
                except ValueError:
                    wait = 0
                self.sleep(max(wait, min(2 ** attempt * 2, 60)))
                continue
            if resp.status_code >= 400:
                msg = _error_message(resp)
                # 401/403/404: the key, the sharing or the sheet id is wrong, not this data: retry later.
                permanent = resp.status_code not in (401, 403, 404)
                hint = " (share the sheet with the service account's e-mail as Editor, and check JOB_SHEET_ID)" \
                    if resp.status_code in (403, 404) else ""
                raise NotifyError(f"Google Sheets answered HTTP {resp.status_code}: {msg}{hint}", permanent=permanent)
            try:
                return resp.json() if resp.content else {}
            except ValueError:
                return {}
        raise NotifyError("Google Sheets kept rate-limiting or failing; giving up for now")

    # -- values ------------------------------------------------------------------------------------
    def get_values(self, rng: str) -> list[list[str]]:
        data = self.request("GET", f"/values/{quote(rng, safe='!:')}", params={"valueRenderOption": "FORMATTED_VALUE"})
        return data.get("values") or []

    def append(self, rng: str, rows: list[list]) -> dict:
        return self.request("POST", f"/values/{quote(rng, safe='!:')}:append",
                            params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
                            body={"values": rows})

    def update(self, data: list[dict]) -> dict:
        """data: [{"range": "Jobs!T5", "values": [["..."]]}, ...] (RAW: nothing is read as a formula)."""
        return self.request("POST", "/values:batchUpdate", body={"valueInputOption": "RAW", "data": data})

    # -- tabs --------------------------------------------------------------------------------------
    def tab_titles(self) -> list[str]:
        meta = self.request("GET", "", params={"fields": "sheets.properties.title"})
        return [s["properties"]["title"] for s in meta.get("sheets") or []]

    def ensure_tabs(self, tabs: dict[str, list[str]], log=print) -> list[str]:
        """Create missing tabs, each with its header row frozen; write headers into an empty row 1, and
        add headers a tab lacks after its last one (a newer version's columns). Never moves, renames or
        clears anything. Returns what it did, for the log."""
        done = []
        existing = set(self.tab_titles())
        missing = [t for t in tabs if t not in existing]
        if missing:
            self.request("POST", ":batchUpdate", body={"requests": [
                {"addSheet": {"properties": {"title": t, "gridProperties": {"frozenRowCount": 1}}}} for t in missing]})
            done += [f"created tab {t}" for t in missing]
        for t, headers in tabs.items():
            row1 = (self.get_values(f"{t}!1:1") or [[]])[0]
            if not row1:
                self.update([{"range": f"{t}!A1", "values": [headers]}])
                done.append(f"wrote headers of {t}")
                continue
            have = {str(h).strip().lower() for h in row1}
            missing = [h for h in headers if h not in have]
            if missing:
                self.update([{"range": f"{t}!{col_letter(len(row1))}1", "values": [missing]}])
                done.append(f"added column(s) {', '.join(missing)} to {t}")
        return done


    def tab_id(self, tab: str) -> int | None:
        meta = self.request("GET", "", params={"fields": "sheets.properties"})
        return next((s["properties"].get("sheetId", 0) for s in meta.get("sheets") or []
                     if s["properties"]["title"] == tab), None)

    def delete_rows(self, tab: str, numbers: list[int]) -> None:
        """Delete these 1-based rows, bottom-up in contiguous blocks, in one atomic request."""
        sid = self.tab_id(tab)
        if sid is None or not numbers:
            return
        blocks: list[list[int]] = []
        for n in sorted(set(numbers), reverse=True):
            if blocks and blocks[-1][0] == n + 1:
                blocks[-1][0] = n
            else:
                blocks.append([n, n])
        self.request("POST", ":batchUpdate", body={"requests": [{"deleteDimension": {"range": {
            "sheetId": sid, "dimension": "ROWS", "startIndex": lo - 1, "endIndex": hi}}} for lo, hi in blocks]})

    def text_columns(self, tab: str, names: list[str]) -> list[str]:
        """Format the named columns of `tab` (below the header) as Plain text, so an ID typed into the
        sheet stays a string (as a number, Google keeps ~15 digits and a Discord ID is lost)."""
        sheet_id = self.tab_id(tab)
        row1 = [str(h).strip().lower() for h in (self.get_values(f"{tab}!1:1") or [[]])[0]]
        cols = [(n, row1.index(n)) for n in names if n in row1]
        if sheet_id is None or not cols:
            return []
        self.request("POST", ":batchUpdate", body={"requests": [{"repeatCell": {
            "range": {"sheetId": sheet_id, "startRowIndex": 1, "startColumnIndex": i, "endColumnIndex": i + 1},
            "cell": {"userEnteredFormat": {"numberFormat": {"type": "TEXT"}}},
            "fields": "userEnteredFormat.numberFormat"}} for _, i in cols]})
        return [n for n, _ in cols]


def _error_message(resp) -> str:
    try:
        return str((resp.json().get("error") or {}).get("message") or "")[:200]
    except (ValueError, AttributeError):
        return resp.text[:200]


class SheetSink:
    """Runner notifier for delivery: sheet. `send_batch` appends one row per notification to `Jobs`.
    Keys already in column A are skipped, so a message resent after a crash never adds a second row."""

    max_chars = None  # no per-message character limit, unlike Discord

    def __init__(self, client: SheetClient, max_batch: int = 100, log=print):
        self.client = client
        self.max_batch = max(1, int(max_batch))
        self.log = log
        self._keys: set[str] | None = None

    def _prepare(self) -> None:
        if self._keys is not None:
            return
        self.client.ensure_tabs({JOBS_TAB: JOBS_HEADERS})
        self._keys = {r[0] for r in self.client.get_values(f"{JOBS_TAB}!A2:A") if r}
        try:  # archived rows count too: a posting is never added back after it was archived
            self._keys |= {r[0] for r in self.client.get_values(f"{ARCHIVE_TAB}!A2:A") if r}
        except NotifyError as e:
            if "HTTP 400" not in str(e):  # 400: no Archive tab yet
                raise

    def send(self, n: Notification) -> None:
        self.send_batch([n])

    def send_batch(self, notes: list[Notification]) -> None:
        self._prepare()
        rows, keys = [], []
        for n in notes:
            row = job_row(n)
            if row[0] in self._keys or row[0] in keys:
                continue
            rows.append(row)
            keys.append(row[0])
        if not rows:
            return
        self.client.append(f"{JOBS_TAB}!A1", rows)
        self._keys.update(keys)


def settings(client: SheetClient) -> dict[str, str]:
    """The optional `Settings` tab: column A names, column B values (a missing tab means no settings)."""
    try:
        rows = client.get_values(f"{SETTINGS_TAB}!A1:B")
    except NotifyError as e:
        if "HTTP 400" in str(e):  # "Unable to parse range": no such tab
            return {}
        raise
    return {str(r[0]).strip().lower(): str(r[1]).strip() for r in rows if len(r) >= 2 and r[0]}


def now_iso() -> str:
    return dates.iso(dates.utcnow())


RATING_ACTIVE_MINUTES = 45  # a rated_at this recent means the rating task may still be writing


def archive_old_rows(client: SheetClient, days: float, now, log=print) -> int:
    """Move Jobs rows found more than `days` ago to the Archive tab (created when missing): copy them
    there first, then delete them from Jobs, so a failure in between leaves a copy, never a loss.
    Skipped while the Claude rating task may be writing (it addresses rows by position); an unrated
    row waits a week longer. Returns the number of rows moved."""
    if not days:
        return 0
    values = client.get_values(f"{JOBS_TAB}!A1:T")
    if len(values) < 2:
        return 0
    headers = [str(h).strip().lower() for h in values[0]]

    def cell(r, name):
        i = headers.index(name) if name in headers else -1
        return str(r[i]).strip() if 0 <= i < len(r) else ""

    rows = values[1:]
    recent = [dates.to_datetime(cell(r, "rated_at")) for r in rows]
    if any(dt and now - dt < timedelta(minutes=RATING_ACTIVE_MINUTES) for dt in recent):
        log("Archive: the rating task wrote in the last 45 minutes; not moving rows now")
        return 0
    cutoff = now - timedelta(days=float(days))
    old = []
    for i, r in enumerate(rows):
        found = dates.to_datetime(cell(r, "found_at"))
        # An unrated row gets a week more, in case the rating task is about to reach it.
        if cell(r, "job_key") and found and found < cutoff and (cell(r, "rating_status") or found < cutoff - timedelta(days=7)):
            old.append((i + 2, r))
    if not old:
        return 0
    client.ensure_tabs({ARCHIVE_TAB: JOBS_HEADERS})
    have = {r[0] for r in client.get_values(f"{ARCHIVE_TAB}!A2:A") if r}
    copy = [[_cell(c) for c in r] + [""] * (len(JOBS_HEADERS) - len(r)) for _, r in old if r[0] not in have]
    if copy:
        client.append(f"{ARCHIVE_TAB}!A1", copy)
    client.delete_rows(JOBS_TAB, [n for n, _ in old])
    log(f"Archive: moved {len(old)} row(s) found before {cutoff.date()} to tab {ARCHIVE_TAB}")
    return len(old)
