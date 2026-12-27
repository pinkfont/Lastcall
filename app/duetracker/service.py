"""The functions the CLI, a scheduler, and later the Telegram bot all call."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol
from zoneinfo import ZoneInfo

from .db import Store, SyncResult
from .fetcher import FeedError, fetch_feed
from .parser import parse_feed
from .politemall_api import ids_from_link, quiz_id_from_link

# Check the same window History shows (14 days), so past work that was submitted
# isn't listed as incomplete just because it was never checked.
LOOKBACK = timedelta(days=14)


def sync_user(store: Store, user_id: int, feed_source: str, tz: str,
              now: datetime | None = None) -> SyncResult:
    now = now or datetime.now(ZoneInfo(tz))
    try:
        text = fetch_feed(feed_source)
        try:
            items = parse_feed(text, tz=tz)
        except Exception as exc:
            raise FeedError(f"The calendar feed couldn't be read ({exc.__class__.__name__}). "
                            "POLITEMall may have changed its format.", reason="unreadable") from exc
    except FeedError as exc:
        store.feed_failed(user_id, exc.reason, now)
        raise
    result = store.sync(user_id, items, now)
    if result.suspect:
        store.feed_failed(user_id, "dropped", now)
    else:
        store.feed_ok(user_id)
    return result


class SubmissionSource(Protocol):
    def find_folder_id(self, ou: int, title: str) -> int | None: ...
    def has_submitted(self, ou: int, db: int) -> bool | None: ...
    def find_quiz_id(self, ou: int, title: str) -> int | None: ...
    def has_completed_quiz(self, ou: int, quiz_id: int) -> bool | None: ...
    def has_completed_content(self, ou: int, title: str) -> bool | None: ...


@dataclass
class AutoDoneResult:
    marked: list[str] = field(default_factory=list)  # "C207 Week 6 Deliverables"
    checked: int = 0
    unknown: int = 0  # couldn't tell (no ids found, or no access)
    status: str = "ok"  # ok | not_logged_in | expired | error
    error: str = ""
    new_items: list[str] = field(default_factory=list)   # found outside the calendar
    items: list = field(default_factory=list)              # ApiItems, for pushing to a server
    announcements: list = field(default_factory=list)      # deadline-like announcements


def check_submissions(store: Store, user_id: int, client: SubmissionSource,
                      now: datetime) -> AutoDoneResult:
    """Mark work done when POLITEMall shows it: a submission, a quiz attempt, or completed content."""
    result = AutoDoneResult()
    for row in store.assignments_to_check(user_id, now - LOOKBACK):
        ou, db = ids_from_link(row["link"])
        if row["kind"] not in ("assignment", "quiz"):
            # e-learning / SCORM / other content: POLITEMall's own completion tracking
            if ou is None:
                result.unknown += 1
                continue
            item_id, title = ou, row["title"]
            check = lambda course, _id, title=title: client.has_completed_content(course, title)  # noqa: E731
        elif row["kind"] == "quiz":
            item_id = quiz_id_from_link(row["link"])
            if ou is not None and item_id is None:
                item_id = client.find_quiz_id(ou, row["title"])
            check = client.has_completed_quiz
        else:
            item_id = db
            if ou is not None and item_id is None:
                item_id = client.find_folder_id(ou, row["title"])
            check = client.has_submitted
        if ou is None or item_id is None:
            result.unknown += 1
            continue

        submitted = check(ou, item_id)
        result.checked += 1
        if submitted is None:
            result.unknown += 1
        elif submitted:
            store.set_done(user_id, row["id"], done=True, source="auto")
            store.add_notification(user_id, row["id"], "submitted")
            result.marked.append(f"{row['module_code']} {row['title']}")
    return result


def read_courses(store: Store, user_id: int, client, base_url: str, now: datetime):
    """Pull assignments/quizzes/announcements straight from POLITEMall into the database."""
    from .courses import collect

    feed_rows = store.conn.execute(
        "SELECT link, title, module_code, due_at FROM deliverables WHERE user_id = ? AND source = 'feed'",
        (user_id,)).fetchall()
    items, news, names = collect(client, feed_rows, base_url, now, store.module_prefs(user_id))
    store.set_meta(f"courses:{user_id}", "\n".join(names))
    new = apply_course_data(store, user_id, items, news, now)
    return items, news, new


def apply_course_data(store: Store, user_id: int, items: list, news: list, now: datetime) -> list:
    """Store items + announcements. The first run is silent (no alerts for what already exists)."""
    seeded = store.get_meta(f"api_seeded:{user_id}") == "1"
    new = store.sync_api(user_id, items, now, alert_new=seeded)
    store.set_meta(f"api_seeded:{user_id}", "1")
    store.add_announcements(user_id, news)
    return new if seeded else []


def auto_done(store: Store, user_id: int, base_url: str, session_dir: str,
              now: datetime) -> AutoDoneResult:
    """Run the POLITEMall submission check if a login session exists. Never raises."""
    from .politemall_api import NotLoggedIn, SessionExpired, SubmissionClient

    try:
        with SubmissionClient(base_url, session_dir) as client:
            items, news, new = read_courses(store, user_id, client, base_url, now)
            result = check_submissions(store, user_id, client, now)
            result.items, result.announcements = items, news
            result.new_items = [f"{i.module_code} {i.title}" for i in new]
            return result
    except NotLoggedIn:
        return AutoDoneResult(status="not_logged_in")
    except SessionExpired:
        return AutoDoneResult(status="expired")
    except Exception as exc:
        return AutoDoneResult(status="error", error=f"{exc.__class__.__name__}: {exc}")


@dataclass
class JobResult:
    new: int = 0
    rescheduled: int = 0
    removed: int = 0
    reminders: int = 0
    in_feed: int = 0


def run_sync_job(store: Store, user_id: int, feed_source: str, tz: str,
                 now: datetime | None = None) -> JobResult:
    """Feed sync + alerts for new/moved deadlines + reminder planning.

    This is what the scheduler runs every couple of hours.
    """
    from .reminders import plan_reminders

    now = now or datetime.now(ZoneInfo(tz))
    first_sync = store.count_deliverables(user_id) == 0
    try:
        result = sync_user(store, user_id, feed_source, tz, now)
    except FeedError:
        plan_reminders(store, user_id, now)  # known deadlines still need their reminders
        raise

    # Don't alert about all ~100 existing deadlines on the very first sync.
    if not first_sync:
        for item in result.new:
            row = store.get_by_uid(user_id, item.uid)
            store.add_notification(user_id, row["id"], "new")
        for item, _old in result.rescheduled:
            row = store.get_by_uid(user_id, item.uid)
            store.clear_reminders(row["id"])
            store.add_notification(user_id, row["id"], f"rescheduled:{item.due_at.isoformat()}")

    reminders = plan_reminders(store, user_id, now)
    return JobResult(new=len(result.new), rescheduled=len(result.rescheduled),
                     removed=len(result.removed), reminders=reminders,
                     in_feed=result.total_in_feed)
