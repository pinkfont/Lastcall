"""Upload deadlines to a secret GitHub Gist (one-way: Lastcall -> Gist).

One small JSON file, replaced after each sync, so a phone widget can load it from a plain
web link. "Secret" means unlisted, not locked: anyone with the link can read it. So the
file holds no name, no POLITEMall links and no ids. The widget's photo link is in it too, if one
is set (photo.bat). Run `gist.bat` to set it up.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from datetime import datetime, timedelta

import requests

from .config import Settings, save_setting
from .db import Store

log = logging.getLogger("duetracker.gist")

API = "https://api.github.com/gists"
FILE = "lastcall.json"
PAST = timedelta(days=14)    # same window as History
AHEAD = timedelta(days=70)
MOST = 60

_lock = threading.Lock()  # a sync and a Telegram tick can both upload at once


class GistError(RuntimeError):
    """Message is safe to show the user."""


class GistClient:
    def __init__(self, token: str, session=None):
        self.token = token
        self.session = session or requests.Session()

    def _call(self, method: str, url: str, body: dict) -> dict:
        try:
            resp = self.session.request(method, url, json=body, timeout=30, headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            })
        except (requests.RequestException, ValueError) as exc:  # never print the key
            raise GistError(f"Couldn't reach GitHub ({exc.__class__.__name__}).") from None
        if resp.status_code == 401:
            raise GistError("GitHub says the key is wrong or has expired. Run gist.bat with a new one.")
        if resp.status_code == 403:
            raise GistError("GitHub refused. Check that the key has 'Gists: Read and write', or try again later.")
        if resp.status_code == 404:
            raise GistError("GitHub can't find that Gist with this key. Check the key's 'Gists' permission, "
                            "or run gist.bat again.")
        if resp.status_code >= 300:
            raise GistError(f"GitHub answered with error {resp.status_code}.")
        return resp.json() if method != "DELETE" else {}

    def create(self, content: str) -> dict:
        made = self._call("POST", API, {"description": "Lastcall deadlines", "public": False,
                                        "files": {FILE: {"content": content}}})
        if made.get("public"):  # must never be listed
            self._call("DELETE", f"{API}/{made['id']}", {})
            raise GistError("GitHub made the Gist public, so Lastcall deleted it again.")
        return made

    def update(self, gist_id: str, content: str) -> dict:
        return self._call("PATCH", f"{API}/{gist_id}", {"files": {FILE: {"content": content}}})


def payload(store: Store, user_id: int, now: datetime, synced: dict) -> dict:
    """What anyone with the link can read. Keep it to what the widget shows."""
    aliases = store.aliases(user_id)
    items = []
    for row in store.gcal_items(user_id, now - PAST):
        due = datetime.fromisoformat(row["due_at"])
        if due > now + AHEAD or len(items) >= MOST:
            break
        items.append({
            "id": hashlib.sha1(row["uid"].encode()).hexdigest()[:12],
            "module": aliases.get(row["module_code"]) or row["module_code"],
            "title": row["title"],
            "due": due.astimezone(now.tzinfo).isoformat(),
            "done": bool(row["done"]),
            "closes": row["date_kind"] == "open_until",  # closing time, not a due date
        })
    photo = json.loads(store.get_meta(f"widget_photo:{user_id}") or "null")  # set by photo.bat
    return {"version": 1, **synced, "photo": photo, "items": items}


def push(store: Store, user_id: int, client: GistClient, gist_id: str, now: datetime,
         check: str | None = None) -> bool:
    """Upload if something changed. `check` is the submission check's result after a real sync;
    leave it out for a quick upload, so the "last synced" time stays honest."""
    with _lock:
        if check is not None:
            store.set_meta(f"gist_synced:{user_id}", json.dumps(
                {"synced": now.isoformat(timespec="seconds"), "submissions": check}))
        content = _content(store, user_id, now)
        digest = hashlib.sha1(f"{gist_id}\n{content}".encode()).hexdigest()
        if store.get_meta(f"gist_sent:{user_id}") == digest:
            return False
        client.update(gist_id, content)
        store.set_meta(f"gist_sent:{user_id}", digest)
        return True


def push_safely(store: Store, user_id: int, settings: Settings, now: datetime,
                check: str | None = None) -> str:
    """off | ok | what went wrong. Never raises: the upload must not break a sync."""
    if not (settings.gist_token and settings.gist_id):
        return "off"
    try:
        push(store, user_id, GistClient(settings.gist_token), settings.gist_id, now, check)
        return "ok"
    except GistError as exc:
        log.warning("GitHub Gist: %s", exc)
        return str(exc)
    except Exception as exc:
        log.warning("GitHub Gist upload failed: %s", exc.__class__.__name__)
        return f"Unexpected problem ({exc.__class__.__name__})."


def _content(store: Store, user_id: int, now: datetime) -> str:
    saved = store.get_meta(f"gist_synced:{user_id}")
    synced = json.loads(saved) if saved else {"synced": None, "submissions": None}
    return json.dumps(payload(store, user_id, now, synced), ensure_ascii=False, indent=1)


def raw_link(answer: dict) -> str:
    """The file's web link that always gives the newest version (GitHub's own has the version in it)."""
    link = answer.get("files", {}).get(FILE, {}).get("raw_url", "")
    return re.sub(r"/raw/[0-9a-f]+/", "/raw/", link)


# ---- setup (gist.bat) --------------------------------------------------------------

def _ask_key(prompt: str) -> str:
    """A normal prompt, because Windows' hidden one ignores Ctrl+V. Wipes the screen afterwards."""
    typed = input(prompt)
    if os.name == "nt":
        os.system("cls")
    return typed


def setup(store: Store, user_id: int, settings: Settings, now: datetime, ask=_ask_key,
          client_for=GistClient) -> int:
    print("Lastcall will upload your deadlines to a secret GitHub Gist.")
    print("Secret means unlisted: anyone who has the link can read module names, task titles,")
    print("due dates and what's done.\n")
    print("You need a GitHub key that can only edit Gists. The steps are in docs\\GIST.md.")
    print("Paste it below with Ctrl+V or a right-click, then press Enter.")
    print("The screen is cleared straight after, so the key doesn't stay visible.\n")
    keep = " (Enter keeps the current one)" if settings.gist_token else ""
    token = ask(f"GitHub key{keep}: ").strip().strip("\"'\x16") or settings.gist_token
    if not re.fullmatch(r"(github_pat|ghp)_\w+", token):
        print("\nThat doesn't look like a GitHub key (it starts with github_pat_).")
        return 1
    client = client_for(token)
    try:
        if settings.gist_id:
            gist_id = settings.gist_id
            done = client.update(gist_id, _content(store, user_id, now))
        else:
            done = client.create(_content(store, user_id, now))
            gist_id = done["id"]
            save_setting("GIST_ID", gist_id, "GitHub Gist upload (set by gist.bat)")
    except GistError as exc:
        print(f"\n{exc}")
        return 1
    save_setting("GIST_TOKEN", token)
    print("\nConnected. From now on, every sync updates the Gist.")
    print(f"See it at https://gist.github.com/{gist_id}")
    if link := raw_link(done):
        print(f"\nLink for the phone widget (copy it):\n{link}\n")
    print("If serve is open, close it and start it again.")
    return 0
