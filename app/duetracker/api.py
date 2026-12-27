"""REST API: the single backend that the Telegram bot and the web app both use.

Run locally:   python -m duetracker serve      (docs at http://127.0.0.1:8000/docs)

Every endpoint except /health needs the header  X-API-Key: <API_KEY from .env>
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Security
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field

from . import gcal, gist
from .config import Settings, load_settings
from .db import Store
from .fetcher import FeedError
from .service import auto_done, run_sync_job

log = logging.getLogger("duetracker.api")
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


# ---- response / request models -------------------------------------------------

class DeliverableOut(BaseModel):
    id: int
    uid: str
    module_code: str
    module_name: str
    module: str  # what to show: the user's name for the module, or its code
    title: str
    kind: str
    due_at: datetime
    link: str | None
    done: bool
    done_source: str | None
    date_kind: str = "due"  # due | open_until (closes then, no due date) | none (no dates at all)


class NotificationOut(BaseModel):
    id: int
    kind: str
    deliverable: DeliverableOut


class SyncOut(BaseModel):
    in_feed: int
    new: int
    rescheduled: int
    removed: int
    reminders: int
    submitted: int = 0             # assignments newly ticked off from POLITEMall
    submission_check: str = "off"  # ok | not_logged_in | expired | error | off
    calendar: str = "off"          # Google Calendar mirror: ok | off | what went wrong
    gist: str = "off"              # GitHub Gist upload: ok | off | what went wrong


class FeedHealth(BaseModel):
    fails: int                     # failed syncs in a row
    since: datetime
    reason: str                    # link | unreachable | unreadable | dropped (most deadlines vanished)
    warned: str | None             # the reason the bot last told the owner about


class StatusOut(BaseModel):
    last_sync: datetime | None
    submission_check: str          # ok | expired | not_logged_in | error | waiting_for_laptop | off
    mode: str = "local"            # local: this machine checks POLITEMall; remote: a laptop pushes
    last_push: datetime | None = None  # remote mode: when the laptop last reported
    feed: FeedHealth | None = None     # None while the calendar feed works


class ModuleOut(BaseModel):
    code: str
    name: str
    alias: str | None
    following: bool = True       # shown in lists and alerts
    choice: str = "auto"         # auto (detected) | on | off (set by the user in /modules)


class FollowIn(BaseModel):
    follow: bool | None          # True / False, or None to go back to automatic


class AliasIn(BaseModel):
    alias: str = Field(min_length=1, max_length=30)


class OwnerIn(BaseModel):
    chat_id: int


class SubmissionsIn(BaseModel):
    uids: list[str]  # feed UIDs that POLITEMall shows as submitted
    status: str = "ok"  # the laptop's check result: ok | expired | not_logged_in | error
    items: list[dict] = []          # assignments/quizzes the laptop read straight from POLITEMall
    announcements: list[dict] = []  # deadline-like announcements the laptop found


class AnnouncementOut(BaseModel):
    id: int
    module: str
    title: str
    posted_at: datetime | None
    link: str | None


class SubmissionsOut(BaseModel):
    marked_done: list[str]


def _deliverable(row, aliases: dict[str, str] | None = None) -> DeliverableOut:
    return DeliverableOut(
        id=row["id"], uid=row["uid"], module_code=row["module_code"], module_name=row["module_name"],
        module=(aliases or {}).get(row["module_code"]) or row["module_code"],
        title=row["title"], kind=row["kind"], due_at=datetime.fromisoformat(row["due_at"]),
        link=row["link"], done=bool(row["done"]), done_source=row["done_source"],
        date_kind=row["date_kind"] if "date_kind" in row.keys() else "due",
    )


# ---- app factory -----------------------------------------------------------------

def create_app(settings: Settings | None = None, run_scheduler: bool = True,
               check_submissions: bool = True) -> FastAPI:
    settings = settings or load_settings()
    if not settings.api_key:
        raise SystemExit("Set API_KEY in config/.env before starting the API (any long random string).")
    tz = ZoneInfo(settings.timezone)

    def store_dep():
        store = Store(settings.db_path)
        try:
            yield store
        finally:
            store.close()

    def user_dep(store: Store = Depends(store_dep)) -> int:
        return store.ensure_user(settings.user_name, settings.feed_source, settings.timezone)

    def auth(key: str | None = Security(api_key_header)) -> None:
        if not key or not secrets.compare_digest(key, settings.api_key):
            raise HTTPException(status_code=401, detail="Missing or wrong X-API-Key")

    status = {"last_sync": None, "submission_check": "off"}
    sync_lock = threading.Lock()
    last_result: dict[str, SyncOut | None] = {"value": None}

    def sync_once() -> SyncOut:
        """Run one sync. If one is already running (e.g. the scheduler's), wait for it
        and return its result instead of checking POLITEMall twice at the same time."""
        if not sync_lock.acquire(blocking=False):
            with sync_lock:
                if last_result["value"] is not None:
                    return last_result["value"]
            sync_lock.acquire()
        try:
            last_result["value"] = _sync_now()
            return last_result["value"]
        finally:
            sync_lock.release()

    def _sync_now() -> SyncOut:
        """Feed sync, then (if logged in on this machine) the POLITEMall submission check."""
        store = Store(settings.db_path)
        try:
            user_id = store.ensure_user(settings.user_name, settings.feed_source, settings.timezone)
            now = datetime.now(tz)
            r = run_sync_job(store, user_id, settings.feed_source, settings.timezone, now)
            out = SyncOut(in_feed=r.in_feed, new=r.new, rescheduled=r.rescheduled,
                          removed=r.removed, reminders=r.reminders)
            if not check_submissions or settings.submission_check == "off":
                pass
            elif settings.submission_check == "remote":
                # A server can't sign in to POLITEMall; the laptop pushes results instead.
                out.submission_check = store.get_meta("laptop_status") or "waiting_for_laptop"
            else:
                a = auto_done(store, user_id, settings.politemall_url, settings.session_dir, now)
                out.submitted, out.submission_check = len(a.marked), a.status
                out.new += len(a.new_items)
                if a.status == "error":
                    log.warning("submission check failed: %s", a.error)
            status["last_sync"], status["submission_check"] = now, out.submission_check
            out.calendar = gcal.push_safely(store, user_id, settings, now, out.submission_check)
            out.gist = gist.push_safely(store, user_id, settings, now, out.submission_check)
            return out
        finally:
            store.close()

    def update_copies(user_id: int) -> None:
        """After a tick or undo, so the calendar and Gist don't wait for the next sync."""
        store = Store(settings.db_path)
        try:
            gcal.push_safely(store, user_id, settings, datetime.now(tz))
            gist.push_safely(store, user_id, settings, datetime.now(tz))
        finally:
            store.close()

    async def scheduler() -> None:
        """Sync on start, then every SYNC_INTERVAL_MINUTES. Errors are logged, never fatal."""
        while True:
            try:
                result = await asyncio.to_thread(sync_once)
                log.info("scheduled sync: %s", result.model_dump())
            except Exception as exc:
                log.warning("scheduled sync failed: %s", exc)
            await asyncio.sleep(settings.sync_interval_minutes * 60)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        tasks = []
        if run_scheduler:
            tasks.append(asyncio.create_task(scheduler()))
            if settings.telegram_bot_token:
                from .telegram_bot import run_bot
                tasks.append(asyncio.create_task(run_bot(
                    settings.telegram_bot_token, f"http://127.0.0.1:{settings.port}",
                    settings.api_key, settings.timezone, settings.notify_interval_seconds)))
        yield
        for task in tasks:
            task.cancel()

    app = FastAPI(title="Lastcall API", version="0.2.0", lifespan=lifespan,
                  description="Deadlines from POLITEMall, for the Telegram bot and web app.")
    protected = [Depends(auth)]

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/deliverables", response_model=list[DeliverableOut], dependencies=protected)
    def list_deliverables(days: int | None = Query(7, ge=1, le=365, description="Omit with all=true"),
                          all: bool = False, include_done: bool = False,
                          store: Store = Depends(store_dep), user_id: int = Depends(user_dep)):
        now = datetime.now(tz)
        until = None if all else now + timedelta(days=days or 7)
        aliases = store.aliases(user_id)
        return [_deliverable(r, aliases) for r in store.upcoming(user_id, now, until, include_done)]

    @app.post("/deliverables/{item_id}/done", response_model=DeliverableOut, dependencies=protected)
    def mark_done(item_id: int, background: BackgroundTasks, store: Store = Depends(store_dep), user_id: int = Depends(user_dep)):
        row = store.set_done(user_id, item_id, done=True, source="manual")
        if row is None:
            raise HTTPException(404, "No such deliverable")
        background.add_task(update_copies, user_id)
        return _deliverable(row, store.aliases(user_id))

    @app.post("/deliverables/{item_id}/undo", response_model=DeliverableOut, dependencies=protected)
    def undo(item_id: int, background: BackgroundTasks, store: Store = Depends(store_dep), user_id: int = Depends(user_dep)):
        row = store.set_done(user_id, item_id, done=False)
        if row is None:
            raise HTTPException(404, "No such deliverable")
        background.add_task(update_copies, user_id)
        return _deliverable(row, store.aliases(user_id))

    @app.post("/sync", response_model=SyncOut, dependencies=protected)
    async def sync_now():
        try:
            return await asyncio.to_thread(sync_once)
        except FeedError as exc:
            raise HTTPException(502, str(exc))

    @app.post("/submissions", response_model=SubmissionsOut, dependencies=protected)
    def submissions(body: SubmissionsIn, store: Store = Depends(store_dep),
                    user_id: int = Depends(user_dep)):
        """The laptop reports which assignments POLITEMall shows as submitted."""
        store.set_meta("laptop_status", body.status)
        store.set_meta("laptop_last_push", datetime.now(tz).isoformat())
        if body.status == "ok" and (body.items or body.announcements):
            from .courses import ApiItem
            from .service import apply_course_data
            try:
                items = [ApiItem.from_dict(d) for d in body.items]
            except (TypeError, ValueError) as exc:
                raise HTTPException(422, f"Bad item: {exc}")
            apply_course_data(store, user_id, items, body.announcements, datetime.now(tz))
        rows = store.mark_done_by_uids(user_id, body.uids, source="auto")
        return SubmissionsOut(marked_done=[f"{r['module_code']} {r['title']}" for r in rows])

    @app.get("/notifications", response_model=list[NotificationOut], dependencies=protected)
    def notifications(store: Store = Depends(store_dep), user_id: int = Depends(user_dep)):
        """Pending messages for the bot to send. Acknowledge each one after sending."""
        out = []
        aliases = store.aliases(user_id)
        for n in store.pending_notifications(user_id):
            item = store.get(user_id, n["deliverable_id"])
            if n["kind"].startswith("remind_") and item["done"]:
                store.ack_notification(user_id, n["id"])  # finished it already: don't nag
                continue
            out.append(NotificationOut(id=n["id"], kind=n["kind"], deliverable=_deliverable(item, aliases)))
        return out

    @app.post("/notifications/{notification_id}/ack", dependencies=protected)
    def ack(notification_id: int, store: Store = Depends(store_dep), user_id: int = Depends(user_dep)):
        if not store.ack_notification(user_id, notification_id):
            raise HTTPException(404, "No such pending notification")
        return {"acked": notification_id}

    @app.get("/history", response_model=list[DeliverableOut], dependencies=protected)
    def history(days: int = Query(14, ge=1, le=365), store: Store = Depends(store_dep),
                user_id: int = Depends(user_dep)):
        """Completed in the last `days` days, plus overdue items that were never done."""
        now = datetime.now(tz)
        aliases = store.aliases(user_id)
        return [_deliverable(r, aliases) for r in store.history(user_id, now - timedelta(days=days), now)]

    @app.get("/pickers/complete", response_model=list[DeliverableOut], dependencies=protected)
    def complete_choices(store: Store = Depends(store_dep), user_id: int = Depends(user_dep)):
        """What can be marked complete: open items from the last 7 days to 30 days ahead."""
        now = datetime.now(tz)
        aliases = store.aliases(user_id)
        rows = store.open_items(user_id, now - timedelta(days=7), now + timedelta(days=30))
        return [_deliverable(r, aliases) for r in rows]

    @app.get("/pickers/undo", response_model=list[DeliverableOut], dependencies=protected)
    def undo_choices(store: Store = Depends(store_dep), user_id: int = Depends(user_dep)):
        """Recently completed items (last 14 days), newest first."""
        aliases = store.aliases(user_id)
        rows = store.recently_done(user_id, datetime.now(tz) - timedelta(days=14))
        return [_deliverable(r, aliases) for r in rows]

    @app.get("/modules", response_model=list[ModuleOut], dependencies=protected)
    def modules(store: Store = Depends(store_dep), user_id: int = Depends(user_dep)):
        """This semester's modules, plus any the user switched on or off in /modules."""
        aliases, prefs = store.aliases(user_id), store.module_prefs(user_id)
        found = {r["module_code"]: r["module_name"]
                 for r in store.modules(user_id, datetime.now(tz) - timedelta(days=60))}
        for code in prefs:
            found.setdefault(code, "")
        out = []
        for code, name in sorted(found.items()):
            choice = prefs.get(code)
            out.append(ModuleOut(code=code, name=name, alias=aliases.get(code),
                                 following=choice is not False,
                                 choice="auto" if choice is None else ("on" if choice else "off")))
        return out

    @app.put("/modules/{code}/follow", response_model=ModuleOut, dependencies=protected)
    def follow_module(code: str, body: FollowIn, store: Store = Depends(store_dep),
                      user_id: int = Depends(user_dep)):
        """Switch a module on/off for this user (None = automatic again)."""
        code = code.strip()
        if not code or len(code) > 20:
            raise HTTPException(422, "Module code must be 1-20 characters")
        store.set_module_pref(user_id, code, body.follow)
        choice = "auto" if body.follow is None else ("on" if body.follow else "off")
        return ModuleOut(code=code, name="", alias=store.aliases(user_id).get(code),
                         following=body.follow is not False, choice=choice)

    @app.get("/modules/prefs", dependencies=protected)
    def module_prefs(store: Store = Depends(store_dep), user_id: int = Depends(user_dep)):
        """The user's on/off choices (the laptop fetches these before reading courses)."""
        return store.module_prefs(user_id)

    @app.put("/modules/{code}/alias", response_model=ModuleOut, dependencies=protected)
    def rename_module(code: str, body: AliasIn, store: Store = Depends(store_dep),
                      user_id: int = Depends(user_dep)):
        alias = " ".join(body.alias.split())
        if not alias:
            raise HTTPException(422, "Name can't be empty")
        store.set_alias(user_id, code, alias)
        return ModuleOut(code=code, name="", alias=alias)

    @app.delete("/modules/{code}/alias", dependencies=protected)
    def reset_module(code: str, store: Store = Depends(store_dep), user_id: int = Depends(user_dep)):
        store.set_alias(user_id, code, None)
        return {"code": code, "alias": None}

    @app.get("/undated", response_model=list[DeliverableOut], dependencies=protected)
    def undated(store: Store = Depends(store_dep), user_id: int = Depends(user_dep)):
        """Assignments/quizzes with no dates at all ("📌 No deadline set"), not done."""
        aliases = store.aliases(user_id)
        return [_deliverable(r, aliases) for r in store.undated(user_id)]

    @app.get("/announcements", response_model=list[AnnouncementOut], dependencies=protected)
    def announcements(store: Store = Depends(store_dep), user_id: int = Depends(user_dep)):
        """New announcements that mention deadlines, waiting to be sent."""
        aliases = store.aliases(user_id)
        return [AnnouncementOut(id=r["id"], module=aliases.get(r["module_code"]) or r["module_code"],
                                title=r["title"],
                                posted_at=datetime.fromisoformat(r["posted_at"]) if r["posted_at"] else None,
                                link=r["link"]) for r in store.pending_announcements(user_id)]

    @app.post("/announcements/{ann_id}/ack", dependencies=protected)
    def ack_announcement(ann_id: int, store: Store = Depends(store_dep), user_id: int = Depends(user_dep)):
        if not store.ack_announcement(user_id, ann_id):
            raise HTTPException(404, "No such pending announcement")
        return {"acked": ann_id}

    @app.get("/status", response_model=StatusOut, dependencies=protected)
    def get_status(store: Store = Depends(store_dep), user_id: int = Depends(user_dep)):
        """Last sync time, and whether the feed and the POLITEMall submission check are working."""
        feed = store.feed_health(user_id)
        if settings.submission_check == "remote":
            pushed = store.get_meta("laptop_last_push")
            return StatusOut(last_sync=status["last_sync"],
                             submission_check=store.get_meta("laptop_status") or "waiting_for_laptop",
                             mode="remote",
                             last_push=datetime.fromisoformat(pushed) if pushed else None, feed=feed)
        return StatusOut(**status, mode=settings.submission_check, feed=feed)

    @app.post("/status/feed/ack", dependencies=protected)
    def ack_feed_warning(store: Store = Depends(store_dep), user_id: int = Depends(user_dep)):
        """The bot has warned the owner about the feed; don't repeat it until the feed recovers."""
        store.feed_warned(user_id)
        return {"acked": True}

    @app.get("/telegram/owner", dependencies=protected)
    def telegram_owner(store: Store = Depends(store_dep), user_id: int = Depends(user_dep)):
        return {"chat_id": store.telegram_owner(user_id)}

    @app.post("/telegram/owner", dependencies=protected)
    def claim_owner(body: OwnerIn, store: Store = Depends(store_dep), user_id: int = Depends(user_dep)):
        """Lock the bot to the first chat that sends /start."""
        if store.claim_telegram_owner(user_id, body.chat_id):
            return {"chat_id": body.chat_id}
        if store.telegram_owner(user_id) == body.chat_id:
            return {"chat_id": body.chat_id}
        raise HTTPException(409, "This bot already belongs to someone else")

    return app
