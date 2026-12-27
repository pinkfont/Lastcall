"""Lastcall Telegram bot: a client of the Lastcall REST API.

It talks to Telegram's Bot API directly (long polling) and to the Lastcall API
over HTTP, exactly like any other client would, so it can later run on its own.

Menu (buttons pinned under the chat):   📋 Due · 📅 Due 30 · 🔄 Sync · ☰ More
Less-used actions are / commands (listed by ☰ More and in Telegram's "/" menu):
    /history · /complete · /undo · /rename · /modules · /help

Lists are plain text. Buttons only appear where you're choosing something
(the Mark complete / Undo mark / Rename pickers) and as 🔗 Open on reminders.

Only one chat can use the bot: the first one to send /start becomes the owner.
"""

from __future__ import annotations

import asyncio
import html
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

log = logging.getLogger("duetracker.bot")

PICKER_LIMIT = 20
ALERT_BUTTONS = 8
MAX_MESSAGE = 3900  # Telegram's limit is 4096 characters; leave headroom


def fit_message(text: str, limit: int = MAX_MESSAGE) -> str:
    """Keep a list to ONE Telegram message: whole items only, then "…and N more".

    Items are separated by blank lines, so no item (or HTML tag) is ever cut in half."""
    if len(text) <= limit:
        return text
    blocks = text.split("\n\n")
    kept = [blocks[0]]  # the heading
    for i, block in enumerate(blocks[1:], start=1):
        more = f"\n\n…and {len(blocks) - i} more"
        if len("\n\n".join(kept + [block])) + len(more) > limit:
            return "\n\n".join(kept) + more
        kept.append(block)
    return "\n\n".join(kept)

# Menu button text -> action. Slash commands map to the same actions.
BTN_DUE, BTN_DUE30, BTN_SYNC = "📋 Due", "📅 Due 30", "🔄 Sync"
BTN_MORE = "☰ More"
# Former buttons, still understood if someone taps an old keyboard:
BTN_HISTORY, BTN_COMPLETE, BTN_UNDO, BTN_RENAME = "🕘 History", "✅ Mark complete", "↩️ Undo mark", "✏️ Rename module"
MENU = {"keyboard": [[{"text": BTN_DUE}, {"text": BTN_DUE30}],
                     [{"text": BTN_SYNC}, {"text": BTN_MORE}]],
        "resize_keyboard": True, "is_persistent": True}
ACTIONS = {
    BTN_DUE: "due", "/due": "due",
    BTN_DUE30: "due30", "/due30": "due30",
    BTN_SYNC: "sync", "/sync": "sync",
    BTN_HISTORY: "history", "/history": "history",
    BTN_COMPLETE: "complete", "/complete": "complete",
    BTN_UNDO: "undo", "/undo": "undo",
    BTN_RENAME: "rename", "/rename": "rename",
    BTN_MORE: "more", "/more": "more",
    "/modules": "modules",
    "/help": "help", "/menu": "help",
}
COMMANDS = [  # shown in Telegram's "/" menu
    {"command": "due", "description": "What's due in the next 7 days"},
    {"command": "due30", "description": "What's due in the next 30 days"},
    {"command": "sync", "description": "Fetch the latest from POLITEMall"},
    {"command": "history", "description": "Completed and missed, last 14 days"},
    {"command": "complete", "description": "Mark something as complete"},
    {"command": "undo", "description": "Undo a completed mark"},
    {"command": "rename", "description": "Give a module a friendlier name"},
    {"command": "modules", "description": "Choose which modules Lastcall follows"},
    {"command": "help", "description": "What Lastcall does"},
]

MORE = (
    "<b>More</b>: tap a command\n\n"
    "/history: completed and missed, last 14 days\n"
    "/complete: mark something as complete\n"
    "/undo: undo a completed mark\n"
    "/rename: give a module a friendlier name\n"
    "/modules: choose which modules Lastcall follows\n"
    "/help: what Lastcall does"
)

HEADINGS = {
    "remind_3d": "⏰ Due in 3 days",
    "remind_1d": "⏰ Due tomorrow",
    "remind_morning": "🔴 Due today",
    "new": "🆕 New deliverable",
    "submitted": "✅ Submitted on POLITEMall",
}
HELP = (
    "<b>Lastcall</b>: your POLITEMall deadlines\n\n"
    "📋 <b>Due</b>: next 7 days  ·  📅 <b>Due 30</b>: next 30 days\n"
    "🔄 <b>Sync</b>: fetch from POLITEMall now, then show what's due\n"
    "☰ <b>More</b>: history, marking things complete, module names and choices\n\n"
    "Submitted assignments and completed quizzes are ticked off automatically.\n"
    "I'll also message you at 8 AM 3 days before, the day before and on the day "
    "something is due, and when a deadline is added, moved or submitted."
)
LAPTOP_QUIET_HOURS = 48
LAPTOP_QUIET_WARNING = ("💤 I haven't heard from your laptop in over 2 days, so submissions aren't being "
                        "ticked off automatically. They'll catch up next time your laptop is on.")
EXPIRED_WARNING = ("⚠️ Your POLITEMall login has expired, so I can't see your submissions. "
                   "On your laptop, double-click <b>login</b> and sign in again.")

# Warn about the feed after this many failed syncs in a row, spread over at least this long.
FEED_FAILS, FEED_HOURS = 3, 2
FEED_WARNINGS = {
    "link": ("⚠️ I haven't been able to read your POLITEMall calendar since {since}, so new or moved "
             "deadlines may be missing.\n\nYour feed link has probably changed. In POLITEMall, open "
             "<b>Calendar &gt; Subscribe</b>, copy the link into FEED_URL in {file}, then restart {app}."),
    "unreachable": ("⚠️ POLITEMall hasn't been answering since {since}, so new or moved deadlines may be "
                    "missing. I'll keep trying; there's nothing you need to do."),
    "unreadable": ("⚠️ I haven't been able to understand your POLITEMall calendar since {since}, so new or "
                   "moved deadlines may be missing. POLITEMall may have changed its format, and Lastcall "
                   "may need an update."),
    "dropped": ("⚠️ Most of your upcoming deadlines have been missing from your POLITEMall calendar since "
                "{since}. I've kept them in case that's a fault, so check POLITEMall for changes.\n\n"
                "If they really were deleted, use /complete to clear them, or /modules to switch off a "
                "module you've left."),
}


# ---- thin HTTP clients ---------------------------------------------------------

class TelegramRejected(RuntimeError):
    """Telegram received the request but refused it (bad input), as opposed to a network error."""


class TelegramAPI:
    def __init__(self, token: str, http: httpx.AsyncClient):
        self.base = f"https://api.telegram.org/bot{token}"
        self.http = http

    async def call(self, method: str, **params):
        resp = await self.http.post(f"{self.base}/{method}", json=params, timeout=60)
        data = resp.json()
        if not data.get("ok"):
            raise TelegramRejected(f"Telegram {method} failed: {data.get('description')}")
        return data["result"]

    async def get_updates(self, offset: int | None, timeout: int = 30):
        return await self.call("getUpdates", offset=offset, timeout=timeout,
                               allowed_updates=["message", "callback_query"])

    async def send(self, chat_id: int, text: str, markup=None):
        params = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                  "disable_web_page_preview": True}
        if markup:
            params["reply_markup"] = markup
        return await self.call("sendMessage", **params)

    async def edit(self, chat_id: int, message_id: int, text: str, markup=None):
        params = {"chat_id": chat_id, "message_id": message_id, "text": text,
                  "parse_mode": "HTML", "disable_web_page_preview": True}
        if markup:
            params["reply_markup"] = markup
        return await self.call("editMessageText", **params)

    async def answer(self, callback_id: str, text: str = ""):
        return await self.call("answerCallbackQuery", callback_query_id=callback_id, text=text)

    async def set_commands(self, commands: list[dict]):
        return await self.call("setMyCommands", commands=commands)


class DuetrackerAPI:
    def __init__(self, base_url: str, api_key: str, http: httpx.AsyncClient):
        self.base = base_url.rstrip("/")
        self.headers = {"X-API-Key": api_key}
        self.http = http

    async def _req(self, method: str, path: str, **kw):
        resp = await self.http.request(method, f"{self.base}{path}", headers=self.headers,
                                       timeout=180, **kw)
        resp.raise_for_status()
        return resp.json()

    async def deliverables(self, days: int = 7):
        return await self._req("GET", "/deliverables", params={"days": days})

    async def history(self, days: int = 14):
        return await self._req("GET", "/history", params={"days": days})

    async def complete_choices(self):
        return await self._req("GET", "/pickers/complete")

    async def undo_choices(self):
        return await self._req("GET", "/pickers/undo")

    async def done(self, item_id: int):
        return await self._req("POST", f"/deliverables/{item_id}/done")

    async def undo(self, item_id: int):
        return await self._req("POST", f"/deliverables/{item_id}/undo")

    async def sync(self):
        return await self._req("POST", "/sync")

    async def status(self):
        return await self._req("GET", "/status")

    async def feed_warned(self):
        return await self._req("POST", "/status/feed/ack")

    async def modules(self):
        return await self._req("GET", "/modules")

    async def rename(self, code: str, alias: str):
        return await self._req("PUT", f"/modules/{code}/alias", json={"alias": alias})

    async def reset_name(self, code: str):
        return await self._req("DELETE", f"/modules/{code}/alias")

    async def follow(self, code: str, follow: bool | None):
        return await self._req("PUT", f"/modules/{code}/follow", json={"follow": follow})

    async def notifications(self):
        return await self._req("GET", "/notifications")

    async def undated(self):
        return await self._req("GET", "/undated")

    async def announcements(self):
        return await self._req("GET", "/announcements")

    async def ack_announcement(self, ann_id: int):
        return await self._req("POST", f"/announcements/{ann_id}/ack")

    async def ack(self, notification_id: int):
        return await self._req("POST", f"/notifications/{notification_id}/ack")

    async def owner(self) -> int | None:
        return (await self._req("GET", "/telegram/owner"))["chat_id"]

    async def claim(self, chat_id: int) -> bool:
        try:
            await self._req("POST", "/telegram/owner", json={"chat_id": chat_id})
            return True
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 409:
                return False
            raise


# ---- formatting ------------------------------------------------------------------

def time_left(due_at: datetime, now: datetime) -> str:
    secs = (due_at - now).total_seconds()
    if secs < 0:
        return "overdue"
    days, rem = divmod(int(secs), 86400)
    hours, rem = divmod(rem, 3600)
    if days:
        return f"in {days}d {hours}h"
    return f"in {hours}h {rem // 60}m"


def fmt_when(dt: datetime) -> str:
    """'Sun 29 Nov, 11:59 PM' / 'Fri 27 Nov, 2:49 PM'."""
    return f"{dt:%a %d %b}, {dt.hour % 12 or 12}:{dt:%M %p}"


def _due(item: dict, tz: ZoneInfo) -> datetime:
    due = datetime.fromisoformat(item["due_at"])
    if due.year >= 9999:  # "no deadline" placeholder: converting it would overflow
        return due
    return due.astimezone(tz)


def _name(item: dict) -> str:
    return f"<b>{html.escape(item['module'])}</b> · {html.escape(item['title'])}"


def when_text(item: dict, tz: ZoneInfo, now: datetime) -> str:
    """'Sun 29 Nov, 11:59 PM · in 3d 5h' / 'open until Sat 31 Jan, …' / 'no deadline set'."""
    kind = item.get("date_kind", "due")
    if kind == "none":
        return "no deadline set"
    due = _due(item, tz)
    prefix = "open until " if kind == "open_until" else ""
    return f"{prefix}{fmt_when(due)} · {time_left(due, now)}"


def due_list(items: list[dict], days: int, tz: ZoneInfo, now: datetime,
             undated: list[dict] | None = None, show_undated: bool = False) -> str:
    """The Due list. Items with no dates are listed in full (Due 30) or just counted (Due)."""
    undated = undated or []
    if items:
        blocks = [f"📋 <b>Due in the next {days} days ({len(items)})</b>"]
        blocks += [f"{_name(item)}\n{when_text(item, tz, now)}" for item in items]
    else:
        blocks = [f"📋 Nothing due in the next {days} days 🎉"]
    if undated and show_undated:
        blocks.append(f"📌 <b>No deadline set ({len(undated)})</b>")
        blocks += [_name(item) for item in undated]
    elif undated:
        blocks.append(f"📌 {len(undated)} more with no deadline set (see 📅 Due 30)")
    return "\n\n".join(blocks)


def history_list(items: list[dict], tz: ZoneInfo) -> str:
    if not items:
        return "🕘 Nothing completed or missed in the last 14 days."
    lines = ["🕘 <b>Last 14 days</b>\n✅ done · ❌ not done · ⚪ not checked automatically"]
    for item in items:
        due = _due(item, tz)
        if item["done"]:
            how = "auto" if item.get("done_source") == "auto" else "manual"
            when = "no deadline set" if item.get("date_kind") == "none" else f"due {due:%a %d %b}"
            lines.append(f"✅ {_name(item)} ({how})\n      {when}")
        elif item.get("kind") in ("assignment", "quiz", "elearning"):
            lines.append(f"❌ {_name(item)} (incomplete)\n      was due {due:%a %d %b}")
        else:  # discussions etc. aren't auto-checked
            lines.append(f"⚪ {_name(item)} (not checked)\n      was due {due:%a %d %b}")
    return "\n\n".join(lines)


def alert_line(kind: str, item: dict, tz: ZoneInfo, now: datetime) -> str:
    if kind == "submitted":  # already handed in: the countdown doesn't matter
        if item.get("date_kind") == "none":
            return _name(item)
        return f"{_name(item)}\nwas due {fmt_when(_due(item, tz))}"
    return f"{_name(item)}\n{when_text(item, tz, now)}"


def reminder_text(heading: str, item: dict, tz: ZoneInfo, now: datetime, kind: str = "") -> str:
    return f"<b>{html.escape(heading)}</b>\n{alert_line(kind, item, tz, now)}"


def announcement_lines(anns: list[dict], tz: ZoneInfo) -> list[str]:
    lines = []
    for a in anns:
        posted = datetime.fromisoformat(a["posted_at"]).astimezone(tz) if a.get("posted_at") else None
        when = f"posted {posted:%a %d %b}" if posted else "new announcement"
        lines.append(f"<b>{html.escape(a['module'])}</b> · {html.escape(a['title'])}\n{when} · check it for a deadline")
    return lines


def alerts_message(notes: list[dict], tz: ZoneInfo, now: datetime, anns: list[dict] | None = None):
    """Everything that came up at once, as ONE message grouped by type.

    A single alert keeps its simple layout with one 🔗 Open button. Several alerts become
    sections like "✅ Submitted on POLITEMall (6)", with 🔗 buttons only for items that
    still need doing (not for ones already submitted)."""
    anns = anns or []
    if len(notes) == 1 and not anns:
        note = notes[0]
        heading = notification_heading(note["kind"])
        markup = None if note["kind"] == "submitted" else link_button(note["deliverable"])
        return reminder_text(heading, note["deliverable"], tz, now, note["kind"]), markup

    groups: dict[str, list[dict]] = {}
    for note in notes:
        groups.setdefault(notification_heading(note["kind"]), []).append(note)
    sections = []
    for heading, group in groups.items():
        lines = [f"<b>{html.escape(heading)} ({len(group)})</b>"]
        lines += [alert_line(n["kind"], n["deliverable"], tz, now) for n in group]
        sections.append("\n\n".join(lines))
    if anns:
        sections.append("\n\n".join([f"<b>⚠️ Possible deadline ({len(anns)})</b>"] + announcement_lines(anns, tz)))

    rows = []
    for note in notes:
        item = note["deliverable"]
        if note["kind"] != "submitted" and item.get("link") and len(rows) < ALERT_BUTTONS:
            label = f"🔗 {item['module']} · {item['title']}"
            rows.append([{"text": label if len(label) <= 40 else label[:39] + "…", "url": item["link"]}])
    for a in anns:
        if a.get("link") and len(rows) < ALERT_BUTTONS:
            label = f"🔗 {a['module']} announcement"
            rows.append([{"text": label[:40], "url": a["link"]}])
    return fit_message("\n\n".join(sections)), ({"inline_keyboard": rows} if rows else None)


def link_button(item: dict):
    if not item.get("link"):
        return None
    return {"inline_keyboard": [[{"text": "🔗 Open in POLITEMall", "url": item["link"]}]]}


def picker(items: list[dict], action: str, tz: ZoneInfo):
    """One button per item: 'Database · Week 6 Deliverables · 29 Nov'."""
    rows = []
    for item in items[:PICKER_LIMIT]:
        label = f"{item['module']} · {item['title']}"
        label = label if len(label) <= 48 else label[:47] + "…"
        when = "no deadline" if item.get("date_kind") == "none" else f"{_due(item, tz):%d %b}"
        rows.append([{"text": f"{label} · {when}",
                      "callback_data": f"{action}:{item['id']}"}])
    rows.append([{"text": "✖️ Cancel", "callback_data": "cancel"}])
    return {"inline_keyboard": rows}


def notification_heading(kind: str) -> str:
    if kind.startswith("rescheduled"):
        return "📅 Deadline moved"
    return HEADINGS.get(kind, "📌 Update")


# ---- the bot ---------------------------------------------------------------------

class Bot:
    def __init__(self, tg: TelegramAPI, api: DuetrackerAPI, tz: str = "Asia/Singapore"):
        self.tg, self.api, self.tz = tg, api, ZoneInfo(tz)
        self.owner: int | None = None
        self.warned_expired = False
        self.warned_quiet = False
        self.renaming: str | None = None  # module code waiting for a new name
        self.adding_module = False        # waiting for a module code to follow

    def now(self) -> datetime:
        return datetime.now(self.tz)

    async def send_list(self, chat_id: int, text: str, markup=None) -> None:
        """Always exactly one message, however long the list."""
        await self.tg.send(chat_id, fit_message(text), markup)

    async def load_owner(self) -> None:
        self.owner = await self.api.owner()

    # -- incoming --

    async def handle_update(self, update: dict) -> None:
        if "callback_query" in update:
            await self._on_button(update["callback_query"])
        elif "message" in update and "text" in update["message"]:
            await self._on_message(update["message"])

    async def _on_message(self, msg: dict) -> None:
        chat_id = msg["chat"]["id"]
        text = msg["text"].strip()
        first = text.split()[0].split("@")[0].lower() if text.startswith("/") else text

        if first == "/start":
            if self.owner is None and await self.api.claim(chat_id):
                self.owner = chat_id
                await self.tg.send(chat_id, "👋 You're now the owner of this bot.\n\n" + HELP
                                   + "\n\n📚 Tip: after your first 🔄 Sync, check /modules to make sure "
                                     "Lastcall follows the right modules.", MENU)
                await self.tg.send(
                    chat_id, "Want friendlier module names, like <b>Database</b> instead of <b>C207</b>?",
                    {"inline_keyboard": [[{"text": "✏️ Rename modules", "callback_data": "rename"},
                                          {"text": "Maybe later", "callback_data": "cancel"}]]})
            elif chat_id == self.owner:
                await self.tg.send(chat_id, HELP, MENU)
            else:
                await self.tg.send(chat_id, "Sorry, this is a private bot.")
            return

        if chat_id != self.owner:
            return  # ignore strangers silently

        action = ACTIONS.get(first)
        if first == "/due" and text.split()[1:2] == ["30"]:
            action = "due30"
        if action is None and self.renaming:
            await self._finish_rename(chat_id, text)
            return
        if action is None and self.adding_module:
            await self._finish_add_module(chat_id, text)
            return
        self.renaming, self.adding_module = None, False  # any menu action cancels pending input

        if action == "due":
            await self.send_list(chat_id, due_list(await self.api.deliverables(7), 7, self.tz, self.now(),
                                                   await self.api.undated()), MENU)
        elif action == "due30":
            await self.send_list(chat_id, due_list(await self.api.deliverables(30), 30, self.tz, self.now(),
                                                   await self.api.undated(), show_undated=True), MENU)
        elif action == "sync":
            await self._sync(chat_id)
        elif action == "history":
            await self.send_list(chat_id, history_list(await self.api.history(14), self.tz), MENU)
        elif action == "complete":
            await self._show_picker(chat_id, "complete")
        elif action == "undo":
            await self._show_picker(chat_id, "undo")
        elif action == "rename":
            await self._show_modules(chat_id)
        elif action == "modules":
            await self.tg.send(chat_id, *await self._modules_screen())
        elif action == "more":
            await self.tg.send(chat_id, MORE, MENU)
        elif action == "help":
            await self.tg.send(chat_id, HELP, MENU)
        else:
            await self.tg.send(chat_id, "Use the buttons below 👇", MENU)

    async def _sync(self, chat_id: int) -> None:
        status_msg = await self.tg.send(chat_id, "🔄 Syncing with POLITEMall… this can take a minute.")
        try:
            r = await self.api.sync()
        except httpx.HTTPStatusError as exc:
            await self.tg.edit(chat_id, status_msg["message_id"],
                               f"⚠️ Sync failed: {html.escape(exc.response.text[:300])}")
            return
        notes = []
        if r.get("submitted"):
            notes.append(f"✅ {r['submitted']} submission(s) detected on POLITEMall.")
        if r.get("new"):
            notes.append(f"🆕 {r['new']} new deliverable(s) (sent as a separate alert).")
        if r.get("submission_check") == "expired":
            notes.append(EXPIRED_WARNING)
        elif r.get("submission_check") == "not_logged_in":
            notes.append("Submissions aren't checked yet: double-click <b>login</b> on your laptop.")
        elif r.get("submission_check") == "waiting_for_laptop":
            notes.append("Submissions are checked from your laptop, which hasn't reported in yet.")
        header = "✔️ Synced." + ("\n" + "\n".join(notes) if notes else "")
        await self.tg.edit(chat_id, status_msg["message_id"], header)
        await self.send_list(chat_id, due_list(await self.api.deliverables(7), 7, self.tz, self.now(),
                                               await self.api.undated()), MENU)

    async def _show_picker(self, chat_id: int, kind: str) -> None:
        if kind == "complete":
            items = await self.api.complete_choices()
            empty, prompt, action = ("Nothing to mark: you're all caught up 🎉",
                                     "✅ <b>Which one did you complete?</b>", "done")
        else:
            items = await self.api.undo_choices()
            empty, prompt, action = ("Nothing completed in the last 14 days.",
                                     "↩️ <b>Which one should be unmarked?</b>", "undo")
        if not items:
            await self.tg.send(chat_id, empty, MENU)
            return
        await self.tg.send(chat_id, prompt, picker(items, action, self.tz))

    async def _show_modules(self, chat_id: int) -> None:
        mods = [m for m in await self.api.modules() if m.get("following", True)]
        if not mods:
            await self.tg.send(chat_id, "No modules found yet. Try 🔄 Sync first.", MENU)
            return
        rows = []
        for m in mods:
            label = f"{m['alias']} ({m['code']})" if m["alias"] else f"{m['code']} · {m['name']}"
            rows.append([{"text": label[:60], "callback_data": f"rename:{m['code']}"}])
        rows.append([{"text": "✖️ Cancel", "callback_data": "cancel"}])
        await self.tg.send(chat_id, "✏️ <b>Which module do you want to rename?</b>", {"inline_keyboard": rows})

    async def _modules_screen(self):
        mods = await self.api.modules()
        lines = ["📚 <b>Your modules</b>",
                 "Lastcall picks this semester's modules automatically. Tap one to switch it off or on."]
        rows = []
        for m in mods:
            mark = "✅" if m["following"] else "❌"
            label = f"{mark} {m['alias'] or m['code']}" + (f" · {m['name']}" if m["name"] else "")
            rows.append([{"text": label[:60], "callback_data": f"follow:{m['code']}"}])
        rows.append([{"text": "➕ Add a module", "callback_data": "addmod"}])
        if not mods:
            lines.append("\nNo modules found yet. Try 🔄 Sync first.")
        return "\n".join(lines), {"inline_keyboard": rows}

    async def _finish_add_module(self, chat_id: int, text: str) -> None:
        self.adding_module = False
        code = text.strip().split()[0].upper()[:20] if text.strip() else ""
        if not code:
            await self.tg.send(chat_id, "Okay, cancelled.", MENU)
            return
        await self.api.follow(code, True)
        await self.tg.send(chat_id, f"📚 Lastcall will follow <b>{html.escape(code)}</b> from the next 🔄 Sync "
                                    "(if you're enrolled in it).", MENU)

    async def _finish_rename(self, chat_id: int, text: str) -> None:
        code, self.renaming = self.renaming, None
        if text == "-":
            await self.api.reset_name(code)
            await self.tg.send(chat_id, f"↩️ <b>{html.escape(code)}</b> is back to its original code.", MENU)
            return
        full = " ".join(text.split())
        name = full[:30].rstrip()
        await self.api.rename(code, name)
        note = " (shortened to 30 characters)" if len(full) > 30 else ""
        await self.tg.send(chat_id, f"✏️ <b>{html.escape(code)}</b> will now show as "
                                    f"<b>{html.escape(name)}</b>{note}.", MENU)

    async def _on_button(self, query: dict) -> None:
        chat_id = query["message"]["chat"]["id"]
        message_id = query["message"]["message_id"]
        if chat_id != self.owner:
            await self.tg.answer(query["id"])
            return
        action, _, value = query.get("data", "").partition(":")

        if action == "follow" and value:
            mods = {m["code"]: m for m in await self.api.modules()}
            now_following = not mods.get(value, {}).get("following", True)
            await self.api.follow(value, now_following)
            await self.tg.answer(query["id"], "Following ✅" if now_following else "Switched off ❌")
            await self.tg.edit(chat_id, message_id, *await self._modules_screen())
            return

        if action == "addmod":
            self.adding_module = True
            await self.tg.answer(query["id"])
            await self.tg.send(chat_id, "➕ Send the module code to follow, e.g. <b>C206</b>.")
            return

        if action == "cancel":
            self.renaming, self.adding_module = None, False
            await self.tg.answer(query["id"])
            await self.tg.edit(chat_id, message_id, "Okay, cancelled.")
            return

        if action == "rename" and not value:  # "Rename modules" from onboarding
            await self.tg.answer(query["id"])
            await self.tg.edit(chat_id, message_id, "Let's do it 👇")
            await self._show_modules(chat_id)
            return

        if action == "rename":
            self.renaming = value
            await self.tg.answer(query["id"])
            await self.tg.edit(chat_id, message_id,
                               f"✏️ Send the new name for <b>{html.escape(value)}</b> (up to 30 characters).\n"
                               f"Send <b>-</b> to go back to the original code.")
            return

        if action in ("done", "undo") and value.isdigit():
            try:
                item = await (self.api.done(int(value)) if action == "done" else self.api.undo(int(value)))
            except httpx.HTTPStatusError:
                await self.tg.answer(query["id"], "That deliverable no longer exists.")
                return
            await self.tg.answer(query["id"], "Marked complete ✅" if action == "done" else "Unmarked")
            verb = "✅ Marked complete" if action == "done" else "↩️ Unmarked"
            await self.tg.edit(chat_id, message_id, f"{verb}: {_name(item)}")
            return

        await self.tg.answer(query["id"])

    # -- outgoing --

    async def warn_if_login_expired(self) -> None:
        """Tell the owner once when the POLITEMall session runs out."""
        if self.owner is None:
            return
        status = await self.api.status()
        check = status["submission_check"]
        if check == "expired" and not self.warned_expired:
            await self.tg.send(self.owner, EXPIRED_WARNING)
            self.warned_expired = True
        elif check == "ok":
            self.warned_expired = False

        # Server mode: the laptop does the checking. Say so once if it goes quiet.
        if status.get("mode") == "remote" and status.get("last_push"):
            quiet = (self.now() - datetime.fromisoformat(status["last_push"])).total_seconds() / 3600
            if quiet > LAPTOP_QUIET_HOURS and not self.warned_quiet:
                await self.tg.send(self.owner, LAPTOP_QUIET_WARNING)
                self.warned_quiet = True
            elif quiet <= LAPTOP_QUIET_HOURS:
                self.warned_quiet = False

    async def _feed_problem(self) -> tuple[dict | None, str]:
        """The feed's health if it's been failing long enough to mention, and the server mode."""
        status = await self.api.status()
        feed = status.get("feed")
        if not feed or feed["warned"] or feed["fails"] < FEED_FAILS:
            return None, status["mode"]
        hours = (self.now() - datetime.fromisoformat(feed["since"])).total_seconds() / 3600
        return (feed if hours >= FEED_HOURS else None), status["mode"]

    async def warn_if_feed_broken(self) -> None:
        """Tell the owner once when syncs keep failing, so old deadlines don't look current."""
        if self.owner is None:
            return
        feed, mode = await self._feed_problem()
        if feed and feed["reason"] == "unreachable":
            # Perhaps only this machine was offline and has just reconnected: try once more first.
            try:
                await self.api.sync()
            except httpx.HTTPError:
                pass
            feed, mode = await self._feed_problem()
        if not feed:
            return
        since = datetime.fromisoformat(feed["since"]).astimezone(self.tz)
        remote = mode == "remote"
        await self.tg.send(self.owner, FEED_WARNINGS[feed["reason"]].format(
            since=fmt_when(since), file="deploy/server.env" if remote else "config/.env",
            app="Lastcall on the server" if remote else "<b>serve</b>"))
        await self.api.feed_warned()

    async def deliver_notifications(self) -> int:
        if self.owner is None:
            return 0
        notes = await self.api.notifications()
        anns = await self.api.announcements()
        if not notes and not anns:
            return 0
        text, markup = alerts_message(notes, self.tz, self.now(), anns)
        try:
            await self.tg.send(self.owner, text, markup)
        except TelegramRejected as exc:
            # Telegram refused it (e.g. an odd link). Try once without buttons; if that
            # fails too, drop this batch so later alerts still get through.
            log.warning("alerts rejected (%s); retrying without buttons", exc)
            try:
                await self.tg.send(self.owner, text)
            except TelegramRejected as exc2:
                log.warning("alerts skipped: %s", exc2)
        # Network problems raise other errors before this point: nothing is acked,
        # so the same alerts are retried on the next round.
        for note in notes:
            await self.api.ack(note["id"])
        for a in anns:
            await self.api.ack_announcement(a["id"])
        return len(notes) + len(anns)

    # -- loops --

    async def _handle_safely(self, update: dict) -> None:
        try:
            await self.handle_update(update)
        except Exception as exc:
            log.exception("error handling update: %s", exc)
            # Say so instead of going silent, so a bug never looks like "nothing happened".
            chat = ((update.get("message") or (update.get("callback_query") or {}).get("message") or {})
                    .get("chat") or {}).get("id")
            if chat is not None and chat == self.owner:
                try:
                    await self.tg.send(chat, "⚠️ Something went wrong with that. Try again, or check the serve window for the error.", MENU)
                except Exception:
                    pass

    async def poll_loop(self) -> None:
        offset = None
        running: set[asyncio.Task] = set()
        while True:
            try:
                for update in await self.tg.get_updates(offset):
                    offset = update["update_id"] + 1
                    # Each message runs on its own, so a slow Sync doesn't block other taps.
                    task = asyncio.create_task(self._handle_safely(update))
                    running.add(task)
                    task.add_done_callback(running.discard)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("polling Telegram failed: %s", exc)
                await asyncio.sleep(5)

    async def notify_loop(self, interval_seconds: int) -> None:
        while True:
            try:
                if self.owner is None:
                    await self.load_owner()
                sent = await self.deliver_notifications()
                await self.warn_if_login_expired()
                await self.warn_if_feed_broken()
                if sent:
                    log.info("sent %d notification(s)", sent)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("delivering notifications failed: %s", exc)
            await asyncio.sleep(interval_seconds)


async def run_bot(token: str, api_url: str, api_key: str, tz: str,
                  notify_interval_seconds: int = 60) -> None:
    """Run the bot until cancelled. Waits for the API to be reachable first."""
    async with httpx.AsyncClient() as http:
        api = DuetrackerAPI(api_url, api_key, http)
        bot = Bot(TelegramAPI(token, http), api, tz)
        while True:  # the API may still be starting up
            try:
                await bot.load_owner()
                break
            except Exception:
                await asyncio.sleep(2)
        try:
            me = await bot.tg.call("getMe")
            await bot.tg.set_commands(COMMANDS)
        except Exception as exc:
            log.error("Telegram bot not started: %s. Check TELEGRAM_BOT_TOKEN in config/.env.", exc)
            return
        log.info("Telegram bot @%s running (owner: %s). Send it /start.",
                 me.get("username"), bot.owner or "none yet")
        await asyncio.gather(bot.poll_loop(), bot.notify_loop(notify_interval_seconds))
