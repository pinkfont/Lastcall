"""SQLite storage. Built with a users table from day one, so adding other
students later (onboarding) needs no schema change."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .parser import Deliverable

# Stored as the due date of items that have none, so date queries keep working.
NO_DATE = "9999-12-31T23:59:59+00:00"

# Appended to queries on `deliverables` so modules the user switched off disappear everywhere.
FOLLOWED = ("module_code NOT IN (SELECT p.module_code FROM module_prefs p "
            "WHERE p.user_id = deliverables.user_id AND p.include = 0)")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    feed_source TEXT NOT NULL,
    timezone    TEXT NOT NULL DEFAULT 'Asia/Singapore',
    telegram_chat_id INTEGER,           -- the only Telegram chat the bot answers
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS deliverables (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    uid         TEXT NOT NULL,
    module_code TEXT NOT NULL,
    module_name TEXT NOT NULL,
    title       TEXT NOT NULL,
    kind        TEXT NOT NULL,
    due_at      TEXT NOT NULL,          -- ISO 8601 with offset
    link        TEXT,
    done        INTEGER NOT NULL DEFAULT 0,
    done_at     TEXT,
    done_source TEXT,                   -- 'manual' or 'auto' (confirmed by POLITEMall)
    removed     INTEGER NOT NULL DEFAULT 0,  -- disappeared from the feed
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    UNIQUE (user_id, uid)
);

CREATE INDEX IF NOT EXISTS idx_deliverables_due ON deliverables (user_id, due_at);

-- Friendlier names for module codes, chosen by the user ("C207" -> "Database").
CREATE TABLE IF NOT EXISTS module_aliases (
    user_id     INTEGER NOT NULL REFERENCES users(id),
    module_code TEXT NOT NULL,
    alias       TEXT NOT NULL,
    PRIMARY KEY (user_id, module_code)
);

-- Announcements that mention deadlines ("⚠️ Possible deadline" alerts).
CREATE TABLE IF NOT EXISTS announcements (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    ext_id      TEXT NOT NULL,          -- POLITEMall's id: "<course>-<news id>"
    module_code TEXT NOT NULL,
    title       TEXT NOT NULL,
    posted_at   TEXT,
    link        TEXT,
    notified    INTEGER NOT NULL DEFAULT 0,
    UNIQUE (user_id, ext_id)
);

-- Which modules each user follows. Rows override automatic detection:
-- include = 1 (always follow), include = 0 (never follow).
CREATE TABLE IF NOT EXISTS module_prefs (
    user_id     INTEGER NOT NULL REFERENCES users(id),
    module_code TEXT NOT NULL,
    include     INTEGER NOT NULL,
    PRIMARY KEY (user_id, module_code)
);

-- Small key/value settings, e.g. when the laptop last reported submissions.
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- What was last sent to Google Calendar, so only changes are sent again.
CREATE TABLE IF NOT EXISTS gcal_events (
    user_id INTEGER NOT NULL REFERENCES users(id),
    uid     TEXT NOT NULL,              -- the deliverable's uid
    digest  TEXT NOT NULL,
    PRIMARY KEY (user_id, uid)
);

-- Messages waiting to be delivered (by the Telegram bot, the web app, ...).
CREATE TABLE IF NOT EXISTS notifications (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        INTEGER NOT NULL REFERENCES users(id),
    deliverable_id INTEGER NOT NULL REFERENCES deliverables(id),
    kind           TEXT NOT NULL,      -- new | rescheduled:<due> | remind_3d | remind_1d | remind_morning
    created_at     TEXT NOT NULL,
    sent_at        TEXT,               -- NULL = pending; 'skipped' = superseded by a later reminder
    UNIQUE (deliverable_id, kind)
);
"""


@dataclass
class SyncResult:
    new: list[Deliverable] = field(default_factory=list)
    rescheduled: list[tuple[Deliverable, datetime]] = field(default_factory=list)  # (item, old due)
    removed: list[str] = field(default_factory=list)  # titles
    total_in_feed: int = 0
    suspect: bool = False  # most deadlines vanished at once: nothing was removed


# Lecturers delete a deadline or two. Losing at least this many AND over half of the
# upcoming ones in a single sync looks like a broken feed instead.
SUSPECT_DROP = 3


class Store:
    def __init__(self, path: str | Path = "duetracker.db"):
        self.conn = sqlite3.connect(str(path), timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """Upgrade databases created by older versions in place."""
        user_cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(users)")}
        if "telegram_chat_id" not in user_cols:
            self.conn.execute("ALTER TABLE users ADD COLUMN telegram_chat_id INTEGER")
            self.conn.commit()
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(deliverables)")}
        if "source" not in cols:  # where the item came from: the calendar feed, or POLITEMall directly
            self.conn.execute("ALTER TABLE deliverables ADD COLUMN source TEXT NOT NULL DEFAULT 'feed'")
            self.conn.commit()
        if "date_kind" not in cols:  # due | open_until (no due date, but closes) | none (no dates)
            self.conn.execute("ALTER TABLE deliverables ADD COLUMN date_kind TEXT NOT NULL DEFAULT 'due'")
            self.conn.commit()
        if "done_source" not in cols:
            self.conn.execute("ALTER TABLE deliverables ADD COLUMN done_source TEXT")
            self.conn.execute("UPDATE deliverables SET done_source = 'manual' WHERE done = 1")
            self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ---- users -------------------------------------------------------------

    def ensure_user(self, name: str, feed_source: str, tz: str = "Asia/Singapore") -> int:
        """Single-user mode: user 1 comes from .env and is kept in sync with it."""
        row = self.conn.execute("SELECT id FROM users WHERE name = ?", (name,)).fetchone()
        if row:
            self.conn.execute(
                "UPDATE users SET feed_source = ?, timezone = ? WHERE id = ?", (feed_source, tz, row["id"])
            )
            self.conn.commit()
            return row["id"]
        cur = self.conn.execute(
            "INSERT INTO users (name, feed_source, timezone, created_at) VALUES (?, ?, ?, ?)",
            (name, feed_source, tz, _now()),
        )
        self.conn.commit()
        return cur.lastrowid

    def telegram_owner(self, user_id: int) -> int | None:
        row = self.conn.execute("SELECT telegram_chat_id FROM users WHERE id = ?", (user_id,)).fetchone()
        return row["telegram_chat_id"] if row else None

    def claim_telegram_owner(self, user_id: int, chat_id: int) -> bool:
        """First come, first served: only succeeds if no owner is set yet."""
        with self.conn:
            cur = self.conn.execute(
                "UPDATE users SET telegram_chat_id = ? WHERE id = ? AND telegram_chat_id IS NULL",
                (chat_id, user_id),
            )
        return cur.rowcount == 1

    # ---- sync --------------------------------------------------------------

    def sync(self, user_id: int, items: list[Deliverable], now: datetime) -> SyncResult:
        """Upsert the feed's deliverables and report what changed since last time."""
        result = SyncResult(total_in_feed=len(items))
        stamp = now.isoformat()
        seen_uids = set()
        result.suspect = self._looks_broken(user_id, items, now)

        with self.conn:
            for item in items:
                seen_uids.add(item.uid)
                row = self.conn.execute(
                    "SELECT due_at, removed FROM deliverables WHERE user_id = ? AND uid = ?",
                    (user_id, item.uid),
                ).fetchone()

                if row is None:
                    self.conn.execute(
                        """INSERT INTO deliverables
                           (user_id, uid, module_code, module_name, title, kind, due_at, link,
                            first_seen, last_seen)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (user_id, item.uid, item.module_code, item.module_name, item.title,
                         item.kind, item.due_at.isoformat(), item.link, stamp, stamp),
                    )
                    if item.due_at >= now:
                        result.new.append(item)
                    continue

                old_due = datetime.fromisoformat(row["due_at"])
                if old_due != item.due_at and item.due_at >= now:
                    result.rescheduled.append((item, old_due))
                self.conn.execute(
                    """UPDATE deliverables
                       SET module_code = ?, module_name = ?, title = ?, kind = ?, due_at = ?,
                           link = ?, removed = 0, last_seen = ?
                       WHERE user_id = ? AND uid = ?""",
                    (item.module_code, item.module_name, item.title, item.kind,
                     item.due_at.isoformat(), item.link, stamp, user_id, item.uid),
                )

            if result.suspect:
                return result  # keep everything; what the feed did contain is saved above

            # Upcoming items that vanished from the feed (lecturer deleted/hid them).
            for row in self.conn.execute(
                "SELECT uid, title, due_at FROM deliverables WHERE user_id = ? AND removed = 0 AND source = 'feed'",
                (user_id,),
            ).fetchall():
                if row["uid"] not in seen_uids and datetime.fromisoformat(row["due_at"]) >= now:
                    self.conn.execute(
                        "UPDATE deliverables SET removed = 1 WHERE user_id = ? AND uid = ?",
                        (user_id, row["uid"]),
                    )
                    result.removed.append(row["title"])

        return result

    def _looks_broken(self, user_id: int, items: list[Deliverable], now: datetime) -> bool:
        """Compares how many there are, not which ones, so new UIDs for the same work don't count."""
        rows = self.conn.execute(
            "SELECT uid, due_at, done FROM deliverables WHERE user_id = ? AND removed = 0 AND source = 'feed'",
            (user_id,)).fetchall()
        if not items:
            return bool(rows)  # past work stays in the feed, so it's never empty once it had something
        done = {r["uid"] for r in rows if r["done"]}
        known = {r["uid"] for r in rows if datetime.fromisoformat(r["due_at"]) >= now} - done
        found = sum(1 for i in items if i.uid in known or (i.due_at >= now and i.uid not in done))
        return len(known) - found >= SUSPECT_DROP and found * 2 < len(known)

    # ---- feed health (for the Telegram warning) ------------------------------

    def feed_health(self, user_id: int) -> dict | None:
        """None while the feed works, else {fails, since, reason, warned}."""
        value = self.get_meta(f"feed_health:{user_id}")
        return json.loads(value) if value else None

    def feed_failed(self, user_id: int, reason: str, now: datetime) -> None:
        health = self.feed_health(user_id) or {"fails": 0, "since": now.isoformat(), "warned": None}
        health["fails"] += 1
        if health["warned"] == "unreachable" != reason:
            health["warned"] = None  # "nothing you need to do" no longer holds, so warn again
        health["reason"] = reason
        self.set_meta(f"feed_health:{user_id}", json.dumps(health))

    def feed_ok(self, user_id: int) -> None:
        if self.feed_health(user_id):
            self.set_meta(f"feed_health:{user_id}", "")

    def feed_warned(self, user_id: int) -> None:
        """The owner has been told; stay quiet until the feed recovers."""
        health = self.feed_health(user_id)
        if health and not health["warned"]:
            self.set_meta(f"feed_health:{user_id}", json.dumps(health | {"warned": health["reason"]}))

    # ---- queries -----------------------------------------------------------

    def upcoming(self, user_id: int, now: datetime, until: datetime | None = None,
                 include_done: bool = False) -> list[sqlite3.Row]:
        sql = ("SELECT * FROM deliverables WHERE user_id = ? AND removed = 0 AND date_kind != 'none'"
               f" AND {FOLLOWED} AND due_at >= ?")
        params: list = [user_id, now.isoformat()]
        if until is not None:
            sql += " AND due_at <= ?"
            params.append(until.isoformat())
        if not include_done:
            sql += " AND done = 0"
        sql += " ORDER BY due_at, module_code, title"
        return self.conn.execute(sql, params).fetchall()

    def set_done(self, user_id: int, item_id: int, done: bool = True,
                 source: str = "manual") -> sqlite3.Row | None:
        # An undo is remembered as 'user_undo' so the auto-check won't tick it again.
        with self.conn:
            cur = self.conn.execute(
                "UPDATE deliverables SET done = ?, done_at = ?, done_source = ? WHERE user_id = ? AND id = ?",
                (int(done), _now() if done else None, source if done else "user_undo", user_id, item_id),
            )
        if cur.rowcount == 0:
            return None
        return self.conn.execute("SELECT * FROM deliverables WHERE id = ?", (item_id,)).fetchone()


    def assignments_to_check(self, user_id: int, since: datetime) -> list[sqlite3.Row]:
        """Not-done work due after `since` (includes recently overdue ones)."""
        return self.conn.execute(
            f"""SELECT * FROM deliverables
               WHERE user_id = ? AND kind IN ('assignment', 'quiz', 'elearning', 'peer_evaluation', 'other') AND done = 0 AND removed = 0
                 AND {FOLLOWED}
                 AND COALESCE(done_source, '') != 'user_undo'
                 AND due_at >= ?
               ORDER BY due_at""",
            (user_id, since.isoformat()),
        ).fetchall()


    # ---- lookups / notifications ---------------------------------------------

    def count_deliverables(self, user_id: int) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM deliverables WHERE user_id = ?", (user_id,)
        ).fetchone()[0]

    def get_by_uid(self, user_id: int, uid: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM deliverables WHERE user_id = ? AND uid = ?", (user_id, uid)
        ).fetchone()

    def mark_done_by_uids(self, user_id: int, uids: list[str], source: str = "auto") -> list[sqlite3.Row]:
        """Mark items done by feed UID (stable across machines). Returns newly-done rows."""
        changed = []
        with self.conn:
            for uid in uids:
                row = self.get_by_uid(user_id, uid)
                if row is None or row["done"] or row["done_source"] == "user_undo":
                    continue
                self.conn.execute(
                    "UPDATE deliverables SET done = 1, done_at = ?, done_source = ? WHERE id = ?",
                    (_now(), source, row["id"]),
                )
                self.conn.execute(
                    """INSERT OR IGNORE INTO notifications (user_id, deliverable_id, kind, created_at)
                       VALUES (?, ?, 'submitted', ?)""", (user_id, row["id"], _now()))
                changed.append(row)
        return changed

    def auto_done_uids(self, user_id: int) -> list[str]:
        return [r[0] for r in self.conn.execute(
            "SELECT uid FROM deliverables WHERE user_id = ? AND done = 1 AND done_source = 'auto'",
            (user_id,),
        )]

    def add_notification(self, user_id: int, deliverable_id: int, kind: str,
                         skipped: bool = False) -> bool:
        """Returns True if a new notification was created (False if it already existed)."""
        with self.conn:
            cur = self.conn.execute(
                """INSERT OR IGNORE INTO notifications (user_id, deliverable_id, kind, created_at, sent_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (user_id, deliverable_id, kind, _now(), "skipped" if skipped else None),
            )
        return cur.rowcount == 1

    def clear_reminders(self, deliverable_id: int) -> None:
        """After a deadline moves, its reminders must be planned again."""
        with self.conn:
            self.conn.execute(
                "DELETE FROM notifications WHERE deliverable_id = ? AND kind LIKE 'remind_%'",
                (deliverable_id,),
            )

    def pending_notifications(self, user_id: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            """SELECT n.id, n.kind, n.created_at, d.id AS deliverable_id, d.module_code,
                      d.module_name, d.title, d.kind AS item_kind, d.due_at, d.link, d.done
               FROM notifications n JOIN deliverables d ON d.id = n.deliverable_id
               WHERE n.user_id = ? AND n.sent_at IS NULL
                 AND d.module_code NOT IN (SELECT p.module_code FROM module_prefs p
                                           WHERE p.user_id = d.user_id AND p.include = 0)
               ORDER BY n.id""",
            (user_id,),
        ).fetchall()

    def ack_notification(self, user_id: int, notification_id: int) -> bool:
        with self.conn:
            cur = self.conn.execute(
                "UPDATE notifications SET sent_at = ? WHERE user_id = ? AND id = ? AND sent_at IS NULL",
                (_now(), user_id, notification_id),
            )
        return cur.rowcount == 1

    # ---- history / pickers -----------------------------------------------------

    def history(self, user_id: int, since: datetime, now: datetime) -> list[sqlite3.Row]:
        """Completed since `since`, plus overdue items never marked done. Newest first."""
        return self.conn.execute(
            f"""SELECT * FROM deliverables
               WHERE user_id = ? AND removed = 0 AND {FOLLOWED} AND (
                     (done = 1 AND julianday(done_at) >= julianday(?))
                  OR (done = 0 AND julianday(due_at) < julianday(?) AND julianday(due_at) >= julianday(?)))
               ORDER BY julianday(COALESCE(done_at, due_at)) DESC""",
            (user_id, since.isoformat(), now.isoformat(), since.isoformat()),
        ).fetchall()

    def recently_done(self, user_id: int, since: datetime, limit: int = 20) -> list[sqlite3.Row]:
        return self.conn.execute(
            f"""SELECT * FROM deliverables WHERE user_id = ? AND done = 1 AND {FOLLOWED}
                 AND julianday(done_at) >= julianday(?)
               ORDER BY julianday(done_at) DESC LIMIT ?""",
            (user_id, since.isoformat(), limit),
        ).fetchall()

    def open_items(self, user_id: int, since: datetime, until: datetime) -> list[sqlite3.Row]:
        """Not done, due between `since` (recently overdue) and `until`. For the picker."""
        return self.conn.execute(
            f"""SELECT * FROM deliverables WHERE user_id = ? AND done = 0 AND removed = 0 AND {FOLLOWED}
                 AND ((due_at >= ? AND due_at <= ?) OR date_kind = 'none') ORDER BY due_at""",
            (user_id, since.isoformat(), until.isoformat()),
        ).fetchall()

    # ---- items read directly from POLITEMall ------------------------------------

    def undated(self, user_id: int) -> list[sqlite3.Row]:
        """Items with no dates at all ("📌 No deadline set"), not done."""
        return self.conn.execute(
            f"""SELECT * FROM deliverables WHERE user_id = ? AND date_kind = 'none'
                 AND done = 0 AND removed = 0 AND {FOLLOWED} ORDER BY module_code, title""", (user_id,)).fetchall()

    def sync_api(self, user_id: int, items: list, now: datetime, alert_new: bool) -> list:
        """Upsert items read straight from POLITEMall (not in the calendar feed).

        `items` are ApiItem objects. Returns the newly added ones. Items that disappear
        from POLITEMall (deleted or hidden by the lecturer) are marked removed."""
        stamp, seen, new = now.isoformat(), set(), []
        with self.conn:
            for it in items:
                seen.add(it.uid)
                due = it.due_at.isoformat() if it.due_at else NO_DATE
                row = self.conn.execute("SELECT id FROM deliverables WHERE user_id = ? AND uid = ?",
                                        (user_id, it.uid)).fetchone()
                if row is None:
                    cur = self.conn.execute(
                        """INSERT INTO deliverables (user_id, uid, module_code, module_name, title, kind,
                               due_at, link, source, date_kind, first_seen, last_seen)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'api', ?, ?, ?)""",
                        (user_id, it.uid, it.module_code, it.module_name, it.title, it.kind, due,
                         it.link, it.date_kind, stamp, stamp))
                    new.append(it)
                    if alert_new and (it.date_kind == "none" or (it.due_at and it.due_at >= now)):
                        self.conn.execute(
                            """INSERT OR IGNORE INTO notifications (user_id, deliverable_id, kind, created_at)
                               VALUES (?, ?, 'new', ?)""", (user_id, cur.lastrowid, stamp))
                else:
                    self.conn.execute(
                        """UPDATE deliverables SET module_code = ?, module_name = ?, title = ?, kind = ?,
                               due_at = ?, link = ?, date_kind = ?, removed = 0, last_seen = ?
                           WHERE id = ?""",
                        (it.module_code, it.module_name, it.title, it.kind, due, it.link, it.date_kind,
                         stamp, row["id"]))
            for row in self.conn.execute(
                    "SELECT uid FROM deliverables WHERE user_id = ? AND source = 'api' AND removed = 0",
                    (user_id,)).fetchall():
                if row["uid"] not in seen:
                    self.conn.execute("UPDATE deliverables SET removed = 1 WHERE user_id = ? AND uid = ?",
                                      (user_id, row["uid"]))
        return new

    # ---- announcements ---------------------------------------------------------

    def add_announcements(self, user_id: int, found: list[dict]) -> int:
        """Store deadline-like announcements. The first time, existing ones are recorded
        silently (no alert flood); after that, new ones become pending alerts."""
        first = self.conn.execute("SELECT COUNT(*) FROM announcements WHERE user_id = ?",
                                  (user_id,)).fetchone()[0] == 0
        added = 0
        with self.conn:
            for a in found:
                cur = self.conn.execute(
                    """INSERT OR IGNORE INTO announcements
                           (user_id, ext_id, module_code, title, posted_at, link, notified)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (user_id, a["ext_id"], a["module_code"], a["title"], a.get("posted_at"),
                     a.get("link"), 1 if first else 0))
                added += cur.rowcount
        return 0 if first else added

    def pending_announcements(self, user_id: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            """SELECT * FROM announcements a WHERE user_id = ? AND notified = 0
                 AND module_code NOT IN (SELECT p.module_code FROM module_prefs p
                                         WHERE p.user_id = a.user_id AND p.include = 0)
               ORDER BY posted_at""",
            (user_id,)).fetchall()

    def ack_announcement(self, user_id: int, ann_id: int) -> bool:
        with self.conn:
            cur = self.conn.execute(
                "UPDATE announcements SET notified = 1 WHERE user_id = ? AND id = ? AND notified = 0",
                (user_id, ann_id))
        return cur.rowcount == 1

    def feed_module_codes(self, user_id: int, since: datetime) -> set[str]:
        return {r[0] for r in self.conn.execute(
            "SELECT DISTINCT module_code FROM deliverables WHERE user_id = ? AND source = 'feed' AND due_at >= ?",
            (user_id, since.isoformat()))}

    # ---- Google Calendar mirror --------------------------------------------------

    def gcal_items(self, user_id: int, since: datetime) -> list[sqlite3.Row]:
        """Everything dated from `since` on, done or not, that belongs in the calendar."""
        return self.conn.execute(
            f"""SELECT * FROM deliverables WHERE user_id = ? AND removed = 0 AND date_kind != 'none'
                 AND {FOLLOWED} AND julianday(due_at) >= julianday(?) ORDER BY due_at""",
            (user_id, since.isoformat())).fetchall()

    def gcal_sent(self, user_id: int) -> dict[str, str]:
        return {r["uid"]: r["digest"] for r in self.conn.execute(
            "SELECT uid, digest FROM gcal_events WHERE user_id = ?", (user_id,))}

    def gcal_stale(self, user_id: int) -> list[str]:
        """Sent earlier, but since removed, left without a date, or in a module switched off."""
        return [r[0] for r in self.conn.execute(
            f"""SELECT uid FROM gcal_events WHERE user_id = ? AND uid NOT IN (
                  SELECT uid FROM deliverables WHERE user_id = ? AND removed = 0
                    AND date_kind != 'none' AND {FOLLOWED})""", (user_id, user_id))]

    def set_gcal_sent(self, user_id: int, uid: str, digest: str | None) -> None:
        with self.conn:
            if digest is None:
                self.conn.execute("DELETE FROM gcal_events WHERE user_id = ? AND uid = ?", (user_id, uid))
            else:
                self.conn.execute("INSERT OR REPLACE INTO gcal_events (user_id, uid, digest) VALUES (?, ?, ?)",
                                  (user_id, uid, digest))

    # ---- module names ----------------------------------------------------------

    def aliases(self, user_id: int) -> dict[str, str]:
        return {r["module_code"]: r["alias"] for r in self.conn.execute(
            "SELECT module_code, alias FROM module_aliases WHERE user_id = ?", (user_id,))}

    def set_alias(self, user_id: int, module_code: str, alias: str | None) -> None:
        with self.conn:
            if alias:
                self.conn.execute(
                    """INSERT INTO module_aliases (user_id, module_code, alias) VALUES (?, ?, ?)
                       ON CONFLICT (user_id, module_code) DO UPDATE SET alias = excluded.alias""",
                    (user_id, module_code, alias))
            else:
                self.conn.execute("DELETE FROM module_aliases WHERE user_id = ? AND module_code = ?",
                                  (user_id, module_code))

    def module_prefs(self, user_id: int) -> dict[str, bool]:
        return {r["module_code"]: bool(r["include"]) for r in self.conn.execute(
            "SELECT module_code, include FROM module_prefs WHERE user_id = ?", (user_id,))}

    def set_module_pref(self, user_id: int, module_code: str, include: bool | None) -> None:
        """include=True/False overrides detection; None goes back to automatic."""
        with self.conn:
            if include is None:
                self.conn.execute("DELETE FROM module_prefs WHERE user_id = ? AND module_code = ?",
                                  (user_id, module_code))
            else:
                self.conn.execute(
                    """INSERT INTO module_prefs (user_id, module_code, include) VALUES (?, ?, ?)
                       ON CONFLICT (user_id, module_code) DO UPDATE SET include = excluded.include""",
                    (user_id, module_code, int(include)))

    def modules(self, user_id: int, since: datetime) -> list[sqlite3.Row]:
        """Modules with something due since `since` (i.e. this semester's, not old ones)."""
        return self.conn.execute(
            """SELECT module_code, MAX(module_name) AS module_name FROM deliverables
               WHERE user_id = ? AND removed = 0 AND due_at >= ?
               GROUP BY module_code ORDER BY module_code""",
            (user_id, since.isoformat()),
        ).fetchall()

    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, value))

    def get(self, user_id: int, item_id: int) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM deliverables WHERE user_id = ? AND id = ?", (user_id, item_id)
        ).fetchone()


def _now() -> str:
    return datetime.now().astimezone().isoformat()
