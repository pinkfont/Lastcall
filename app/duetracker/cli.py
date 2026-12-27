"""Command-line interface.

    python -m duetracker login           sign in once so submissions can be detected
    python -m duetracker sync            pull the feed, report changes, auto-tick submitted work
    python -m duetracker serve           run the REST API + scheduler (docs at /docs)
    python -m duetracker calendar        mirror deadlines to Google Calendar (setup)
    python -m duetracker gist            upload deadlines to a secret GitHub Gist (setup)
    python -m duetracker photo           choose the phone widget's background photo
    python -m duetracker due             what's due in the next 7 days
    python -m duetracker due --days 30   ...or any window (--all for everything upcoming)
    python -m duetracker done 12         mark item 12 as submitted
    python -m duetracker undo 12         unmark it
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import gcal, gist, photo
from .config import load_settings
from .db import Store
from .fetcher import FeedError
from .politemall_api import login
from .service import auto_done, sync_user

KIND_LABEL = {
    "assignment": "Assignment",
    "quiz": "Quiz",
    "elearning": "E-learning",
    "peer_evaluation": "Peer eval",
    "discussion": "Discussion",
    "other": "Other",
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="duetracker", description="Lastcall: POLITEMall deadline tracker")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("login", help="sign in to POLITEMall so submissions can be detected")
    sub.add_parser("serve", help="run the REST API and scheduler")
    sub.add_parser("calendar", help="mirror deadlines to a separate Google Calendar (setup)")
    sub.add_parser("gist", help="upload deadlines to a secret GitHub Gist (setup)")
    sub.add_parser("photo", help="choose the phone widget's background photo")
    sub.add_parser("audit", help="list POLITEMall items Lastcall doesn't track yet (read-only)")
    probe = sub.add_parser("probe", help="diagnostics: what POLITEMall shows about courses and quiz pages")
    probe.add_argument("--course", default="C206")
    probe.add_argument("--quiz", default="DevOps Essentials")
    sync = sub.add_parser("sync", help="fetch the feed and update the database")
    sync.add_argument("--no-submissions", action="store_true", help="skip the auto-done check")
    sync.add_argument("--log", action="store_true",
                      help="write output to data/laptop_sync.log (used by the background task)")
    due = sub.add_parser("due", help="list upcoming deliverables")
    due.add_argument("--days", type=int, default=7)
    due.add_argument("--all", action="store_true", help="show everything upcoming")
    due.add_argument("--include-done", action="store_true")
    for name in ("done", "undo"):
        p = sub.add_parser(name)
        p.add_argument("id", type=int)
    args = parser.parse_args(argv)
    if getattr(args, "log", False):
        return _run_logged(args, argv)

    settings = load_settings()
    tz = ZoneInfo(settings.timezone)
    now = datetime.now(tz)
    store = Store(settings.db_path)
    try:
        user_id = store.ensure_user(settings.user_name, settings.feed_source, settings.timezone)

        if args.command == "serve":
            import logging
            import uvicorn
            logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
            from .api import create_app
            store.close()
            print(f"API running at http://{settings.host}:{settings.port}  (docs: /docs). Ctrl+C to stop.")
            uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="info")
            return 0

        if args.command == "calendar":
            return gcal.setup(store, user_id, settings, now)

        if args.command == "gist":
            return gist.setup(store, user_id, settings, now)

        if args.command == "photo":
            return photo.setup(store, user_id, settings, now)

        if args.command == "audit":
            return _audit(store, user_id, settings)

        if args.command == "probe":
            from .paths import DATA_DIR
            from .politemall_api import SubmissionClient
            from .probe import run_probe
            with SubmissionClient(settings.politemall_url, settings.session_dir) as client:
                text = run_probe(client, args.course, args.quiz)
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            (DATA_DIR / "audit_probe.txt").write_text(text, encoding="utf-8")
            print("Saved to data\\audit_probe.txt")
            return 0

        if args.command == "login":
            try:
                login(settings.politemall_url, settings.session_dir)
            except Exception as exc:
                print(f"Login failed: {exc}")
                return 1
            print("Logged in. Submitted assignments will now be ticked off on each sync.")

        elif args.command == "sync":
            try:
                result = sync_user(store, user_id, settings.feed_source, settings.timezone, now)
            except FeedError as exc:
                print(f"Sync failed: {exc}")
                return 1
            print(f"Synced: {result.total_in_feed} deliverables in feed.")
            for item in result.new:
                print(f"  NEW        {item.module_code:<7} {item.title}  (due {_fmt(item.due_at, now)})")
            for item, old in result.rescheduled:
                print(f"  RESCHEDULED {item.module_code:<7} {item.title}: "
                      f"{old:%d %b %H:%M} -> {item.due_at:%d %b %H:%M}")
            for title in result.removed:
                print(f"  REMOVED    {title}")
            if result.suspect:
                print("  WARNING    Most of your upcoming deadlines are missing from the feed. "
                      "Kept them in case POLITEMall is at fault.")
            elif not (result.new or result.rescheduled or result.removed):
                print("  No changes.")
            check = "off"
            if not args.no_submissions:
                _pull_module_prefs(store, user_id, settings)
                result = _auto_done(store, user_id, settings, now)
                _push_auto_done(store, user_id, settings, result.status, result)
                check = result.status
            calendar = gcal.push_safely(store, user_id, settings, now, check)
            if calendar != "off":
                print("Google Calendar updated." if calendar == "ok" else f"Google Calendar: {calendar}")
            uploaded = gist.push_safely(store, user_id, settings, now, check)
            if uploaded != "off":
                print("GitHub Gist updated." if uploaded == "ok" else f"GitHub Gist: {uploaded}")

        elif args.command == "due":
            until = None if args.all else now + timedelta(days=args.days)
            rows = store.upcoming(user_id, now, until, include_done=args.include_done)
            window = "upcoming" if args.all else f"in the next {args.days} days"
            if not rows:
                print(f"Nothing due {window}. (Run `sync` first if this looks wrong.)")
                return 0
            print(f"{len(rows)} due {window}:\n")
            for r in rows:
                due_at = datetime.fromisoformat(r["due_at"])
                tick = ("[a]" if r["done_source"] == "auto" else "[x]") if r["done"] else "[ ]"
                prefix = "open until " if r["date_kind"] == "open_until" else ""
                print(f"{tick} #{r['id']:<4} {r['module_code']:<7} {r['title']}")
                print(f"           {KIND_LABEL.get(r['kind'], r['kind'])} · {prefix}{_fmt(due_at, now)}")
            undated = store.undated(user_id)
            if undated:
                print(f"\n📌 No deadline set ({len(undated)}):")
                for r in undated:
                    print(f"[ ] #{r['id']:<4} {r['module_code']:<7} {r['title']}")

        elif args.command in ("done", "undo"):
            row = store.set_done(user_id, args.id, done=(args.command == "done"))
            if row is None:
                print(f"No deliverable with id {args.id}.")
                return 1
            verb = "Marked done" if args.command == "done" else "Unmarked"
            print(f"{verb}: {row['module_code']} {row['title']}")
            gcal.push_safely(store, user_id, settings, now)
            gist.push_safely(store, user_id, settings, now)
            if args.command == "undo" and row["kind"] == "assignment":
                print("(Auto-done won't tick it again. Mark it done yourself when it's finished.)")
        return 0
    finally:
        store.close()


def _audit(store, user_id, settings) -> int:
    from .audit import render, run_audit, to_json
    from .paths import DATA_DIR
    from .politemall_api import NotLoggedIn, SessionExpired, SubmissionClient

    rows = store.conn.execute(
        "SELECT uid, title, link, module_code, due_at FROM deliverables WHERE user_id = ? AND source = 'feed'",
        (user_id,)).fetchall()
    print("Checking your POLITEMall courses (read-only)... this takes about a minute.\n")
    try:
        with SubmissionClient(settings.politemall_url, settings.session_dir) as client:
            report = run_audit(client, rows)
    except (NotLoggedIn, SessionExpired) as exc:
        print(f"{exc}\nDouble-click login, sign in, then run audit again.")
        return 1
    text = render(report)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "audit_report.txt").write_text(text, encoding="utf-8")
    (DATA_DIR / "audit.json").write_text(to_json(report), encoding="utf-8")
    print(text)
    print("Saved to data\\audit_report.txt")
    return 0


def _run_logged(args, argv) -> int:
    """Background runs have no window: keep the output in data/laptop_sync.log instead."""
    import contextlib
    import io
    from .paths import DATA_DIR

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
        try:
            code = main([a for a in (argv or sys.argv[1:]) if a != "--log"])
        except BaseException as exc:  # still record what went wrong
            print(f"ERROR: {exc.__class__.__name__}: {exc}")
            code = 1
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    (DATA_DIR / "laptop_sync.log").write_text(f"Last run: {stamp}\n\n{buffer.getvalue()}", encoding="utf-8")
    return code


def _auto_done(store, user_id, settings, now):
    result = auto_done(store, user_id, settings.politemall_url, settings.session_dir, now)
    if result.status == "not_logged_in":
        print("\nTip: run login.bat once to tick off submitted assignments automatically.")
    elif result.status == "expired":
        print("\nPOLITEMall login expired: run login.bat again to keep auto-done working.")
    elif result.status == "error":
        print(f"\nCouldn't check submissions this time ({result.error}).")
    else:
        print(f"\nChecked {result.checked} assignment(s) on POLITEMall.")
        for title in result.marked:
            print(f"  SUBMITTED  {title}  (ticked off automatically)")
        for title in result.new_items:
            print(f"  NEW        {title}  (found in POLITEMall, not in your calendar)")
    return result


def _pull_module_prefs(store, user_id, settings) -> None:
    """Server mode: use the module choices made in Telegram (/modules) when reading courses."""
    if not (settings.api_url and settings.api_key):
        return
    import requests
    try:
        resp = requests.get(f"{settings.api_url}/modules/prefs", headers={"X-API-Key": settings.api_key},
                            timeout=30)
        resp.raise_for_status()
        server = resp.json()
    except Exception:
        return  # keep the last known choices
    for code in store.module_prefs(user_id).keys() - server.keys():
        store.set_module_pref(user_id, code, None)
    for code, include in server.items():
        store.set_module_pref(user_id, code, bool(include))


def _push_auto_done(store, user_id, settings, check_status: str = "ok", result=None) -> None:
    """Hybrid mode: send auto-done results from this laptop to the deployed API."""
    if not (settings.api_url and settings.api_key):
        return
    import requests
    uids = store.auto_done_uids(user_id)
    try:
        payload = {"uids": uids, "status": check_status,
                   "items": [i.to_dict() for i in getattr(result, "items", [])],
                   "announcements": getattr(result, "announcements", [])}
        resp = requests.post(f"{settings.api_url}/submissions", json=payload,
                             headers={"X-API-Key": settings.api_key}, timeout=30)
        resp.raise_for_status()
        marked = resp.json()["marked_done"]
        print(f"Pushed to {settings.api_url}: {len(marked)} newly ticked on the server.")
    except Exception as exc:
        print(f"Couldn't push results to {settings.api_url} ({exc.__class__.__name__}).")


def _fmt(due_at: datetime, now: datetime) -> str:
    left = due_at - now
    if left.total_seconds() < 0:
        rel = "overdue"
    elif left.days >= 1:
        rel = f"in {left.days}d {left.seconds // 3600}h"
    else:
        rel = f"in {left.seconds // 3600}h {(left.seconds % 3600) // 60}m"
    return f"{due_at:%a %d %b}, {due_at.hour % 12 or 12}:{due_at:%M %p} ({rel})"
