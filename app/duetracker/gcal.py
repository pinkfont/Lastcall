"""Mirror deadlines into a separate Google Calendar (one-way: Lastcall -> Google).

Anything that can read Google Calendar (a phone widget, the Calendar app) then sees the
same list as Telegram. Finished work gets a "✓ " in front of its title.

Access is a Google service account: a robot account with its own key file, which can only
touch the one calendar you share with it. Run `calendar.bat` to set it up.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from .config import Settings, save_setting
from .db import Store
from .paths import CONFIG_DIR

log = logging.getLogger("duetracker.gcal")

API = "https://www.googleapis.com/calendar/v3/calendars"
SCOPE = "https://www.googleapis.com/auth/calendar.events"
KEEP = timedelta(days=14)  # same window as History; older events stay as they are
DONE_MARK = "✓ "
KIND = {"assignment": "Assignment", "quiz": "Quiz", "elearning": "E-learning",
        "peer_evaluation": "Peer eval", "discussion": "Discussion"}

# One extra event on a fixed old date, out of sight, says when Lastcall last synced.
MARKER_ID = "lcmarker"  # only a-v and 0-9 are allowed
MARKER_AT = datetime(2020, 1, 1, tzinfo=timezone.utc)

_lock = threading.Lock()  # a sync and a Telegram tick can both push at once


class CalendarError(RuntimeError):
    """Message is safe to show the user."""


@dataclass
class PushResult:
    changed: int = 0
    deleted: int = 0


class GoogleCalendar:
    def __init__(self, calendar_id: str, key_file: str | Path, session=None):
        self.calendar_id = calendar_id
        if session is None:
            try:
                from google.auth.transport.requests import AuthorizedSession
                from google.oauth2.service_account import Credentials
            except ImportError:
                raise CalendarError("The Google library is missing. Run setup.bat again.")
            try:
                creds = Credentials.from_service_account_file(str(key_file), scopes=[SCOPE])
            except (OSError, ValueError) as exc:
                raise CalendarError(f"Can't read the Google key file ({exc.__class__.__name__}).")
            session = AuthorizedSession(creds)
        self.session = session

    def _call(self, method: str, event_id: str = "", body: dict | None = None):
        url = f"{API}/{quote(self.calendar_id, safe='')}/events"
        if event_id:
            url += f"/{event_id}"
        for attempt in range(4):
            try:
                resp = self.session.request(method, url, json=body, timeout=30)
            except Exception as exc:  # network or key problems; never print the key
                raise CalendarError(f"Couldn't reach Google Calendar ({exc.__class__.__name__}).")
            busy = resp.status_code == 429 or resp.status_code >= 500 or (
                resp.status_code == 403 and "ratelimit" in resp.text.lower())
            if not busy or attempt == 3:
                return resp
            time.sleep(2 ** attempt)

    def upsert(self, event_id: str, body: dict) -> None:
        resp = self._call("PUT", event_id, body)
        if resp.status_code == 404:  # new event (or the calendar isn't shared: POST says so)
            resp = self._call("POST", body={**body, "id": event_id})
        self._check(resp)

    def delete(self, event_id: str) -> None:
        resp = self._call("DELETE", event_id)
        if resp.status_code not in (404, 410):  # already gone is fine
            self._check(resp)

    @staticmethod
    def _check(resp) -> None:
        if resp.status_code < 300:
            return
        if resp.status_code == 403 and "accessnotconfigured" in resp.text.lower():
            raise CalendarError("The Google Calendar API isn't switched on for your Google Cloud project.")
        if resp.status_code in (403, 404):
            raise CalendarError("Google can't write to that calendar. Check the calendar ID, and that it's "
                                "shared with the robot's email with 'Make changes to events'.")
        raise CalendarError(f"Google Calendar answered with error {resp.status_code}.")


def from_settings(settings: Settings) -> GoogleCalendar | None:
    """None when the calendar isn't set up (the feature is optional)."""
    if not settings.google_calendar_id:
        return None
    key = settings.google_key_file or find_key()
    if not key:
        raise CalendarError("No Google key file in the config folder. Run calendar.bat.")
    return GoogleCalendar(settings.google_calendar_id, key)


def push(store: Store, user_id: int, client: GoogleCalendar, now: datetime,
         check: str | None = None) -> PushResult:
    """Send only what changed. `check` is the submission check's result after a real sync;
    leave it out for a quick push, so the "last synced" time stays honest."""
    result = PushResult()
    with _lock:
        aliases = store.aliases(user_id)
        sent = store.gcal_sent(user_id)
        wanted = store.gcal_items(user_id, now - KEEP)
        for row in wanted:
            body = event_body(row, aliases)
            digest = _digest(client.calendar_id, body)
            if sent.get(row["uid"]) != digest:
                client.upsert(event_id(row["uid"]), body)
                store.set_gcal_sent(user_id, row["uid"], digest)  # saved one by one: a failure resumes
                result.changed += 1
        for uid in store.gcal_stale(user_id):  # deleted by the lecturer, or module switched off
            client.delete(event_id(uid))
            store.set_gcal_sent(user_id, uid, None)
            result.deleted += 1
        if check is not None:
            client.upsert(MARKER_ID, _marker(now, check))
    return result


def push_safely(store: Store, user_id: int, settings: Settings, now: datetime,
                check: str | None = None) -> str:
    """off | ok | what went wrong. Never raises: the calendar must not break a sync."""
    try:
        client = from_settings(settings)
        if client is None:
            return "off"
        push(store, user_id, client, now, check)
        return "ok"
    except CalendarError as exc:
        log.warning("Google Calendar: %s", exc)
        return str(exc)
    except Exception as exc:
        log.warning("Google Calendar push failed: %s", exc.__class__.__name__)
        return f"Unexpected problem ({exc.__class__.__name__})."


def event_id(uid: str) -> str:
    """Google allows only a-v and 0-9 in ids; a hash of the feed UID is stable and fits."""
    return "lc" + hashlib.sha1(uid.encode()).hexdigest()


def event_body(row, aliases: dict[str, str]) -> dict:
    due = datetime.fromisoformat(row["due_at"])
    module = aliases.get(row["module_code"]) or row["module_code"]
    done = bool(row["done"])
    what = KIND.get(row["kind"], "Other")
    if row["date_kind"] == "open_until":
        what += " · open until this time (no due date)"
    lines = [what, "Done" if done else "Not done"]
    if row["link"]:
        lines.append(row["link"])
    return {
        "summary": f"{DONE_MARK if done else ''}{module}: {row['title']}",
        "description": "\n".join(lines),
        "start": {"dateTime": (due - timedelta(minutes=30)).isoformat()},
        "end": {"dateTime": due.isoformat()},  # the deadline is the END of the event
        "status": "confirmed",
        "transparency": "transparent",         # doesn't make you look busy
        "reminders": {"useDefault": False},    # Telegram does the reminding
        **({"colorId": "8"} if done else {}),  # grey
    }


def _marker(now: datetime, check: str) -> dict:
    return {
        "summary": "Lastcall sync",
        "description": json.dumps({"synced": now.isoformat(timespec="seconds"), "submissions": check}),
        "start": {"dateTime": MARKER_AT.isoformat()},
        "end": {"dateTime": (MARKER_AT + timedelta(minutes=30)).isoformat()},
        "status": "confirmed",
        "transparency": "transparent",
        "reminders": {"useDefault": False},
    }


def _digest(calendar_id: str, body: dict) -> str:
    return hashlib.sha1(json.dumps([calendar_id, body], sort_keys=True).encode()).hexdigest()


# ---- setup (calendar.bat) ----------------------------------------------------------

def find_key(folder: Path = CONFIG_DIR) -> Path | None:
    """The newest service-account key in config/, whatever Google named the file."""
    for path in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            if json.loads(path.read_text(encoding="utf-8")).get("type") == "service_account":
                return path
        except (OSError, ValueError, AttributeError):
            continue
    return None


def save_calendar_id(calendar_id: str, env_file: Path = CONFIG_DIR / ".env") -> None:
    save_setting("GOOGLE_CALENDAR_ID", calendar_id, "Google Calendar mirror (set by calendar.bat)", env_file)


def setup(store: Store, user_id: int, settings: Settings, now: datetime, ask=input) -> int:
    key = settings.google_key_file or find_key()
    if not key:
        print("No Google key found. Put the .json key file from Google Cloud into the config folder,")
        print("then run this again. The steps are in docs\\GOOGLE_CALENDAR.md.")
        return 1
    email = json.loads(Path(key).read_text(encoding="utf-8")).get("client_email", "?")
    print("1. In Google Calendar on your computer, open the settings of your Lastcall calendar.")
    print("2. Under sharing, add this email with 'Make changes to events':\n")
    print(f"   {email}\n")
    print("3. Further down, under 'Integrate calendar', copy the Calendar ID.\n")
    old = settings.google_calendar_id
    typed = ask(f"Paste the Calendar ID{' (Enter keeps the current one)' if old else ''}: ").strip()
    calendar_id = typed or old
    if not calendar_id.endswith("@group.calendar.google.com"):
        print("\nThat isn't the ID of a separate calendar (it ends with @group.calendar.google.com).")
        print("Lastcall won't write into your main calendar.")
        return 1
    try:
        result = push(store, user_id, GoogleCalendar(calendar_id, key), now)
    except CalendarError as exc:
        print(f"\n{exc}")
        return 1
    save_calendar_id(calendar_id)
    print(f"\nConnected. {result.changed} deadline(s) sent. From now on, every sync updates the calendar.")
    print("If serve is open, close it and start it again.")
    return 0
