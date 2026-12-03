"""Read your current courses directly from POLITEMall (with your own login).

The calendar feed misses three kinds of things, which this module picks up:
  - assignment folders / quizzes with a due date that isn't in the calendar
  - ones with no due date but an "open until" date        -> date_kind "open_until"
  - ones with no dates at all                              -> date_kind "none" ("📌 No deadline set")
It also finds recent announcements that mention deadlines ("⚠️ Possible deadline").

Only *current* courses are read. POLITEMall keeps old modules (e.g. foundation year)
active forever and won't tell students which semester a course belongs to, so a course
counts as current if it has calendar deadlines in the last 60 days or you opened it in
the last 3 weeks. Each user can override this per module with /modules.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

from .parser import MODULE_RE

PAST_CUTOFF = timedelta(days=14)        # ignore items that closed longer ago than this
NEWS_WINDOW = timedelta(days=30)
RECENTLY_OPENED = timedelta(days=21)
SKIP_NAMES = re.compile(r"\b(for reference|reference only|sample|example|template)\b", re.IGNORECASE)
DEADLINE_WORDS = re.compile(r"\b(due|deadline|submit|submission|hand in|complete by)\b", re.IGNORECASE)


@dataclass
class ApiItem:
    uid: str
    module_code: str
    module_name: str
    title: str
    kind: str                 # assignment | quiz
    due_at: datetime | None   # due date, or the "open until" date, or None
    date_kind: str            # due | open_until | none
    link: str

    def to_dict(self) -> dict:
        d = asdict(self)
        d["due_at"] = self.due_at.isoformat() if self.due_at else None
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "ApiItem":
        d = dict(d)
        d["due_at"] = datetime.fromisoformat(d["due_at"]) if d.get("due_at") else None
        return cls(**d)


def parse_ts(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def split_course(name: str) -> tuple[str, str]:
    match = MODULE_RE.match(name or "")
    if match:
        return match.group(1), match.group(2).strip()
    return (name or "Other")[:20].strip(), name or "Other"


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").lower())


def enrolled_courses(client) -> list[dict]:
    """Every course you're enrolled in: id, name, code, last opened, end date."""
    out, bookmark = [], None
    while True:
        path = f"/d2l/api/lp/{client.lp}/enrollments/myenrollments/?orgUnitTypeId=3"
        if bookmark:
            path += f"&bookmark={bookmark}"
        page = client.get(path) or {}
        for entry in page.get("Items", []):
            ou, access = entry.get("OrgUnit", {}), entry.get("Access", {})
            if not access.get("CanAccess", True):
                continue
            name = ou.get("Name") or ou.get("Code") or str(ou.get("Id"))
            out.append({"id": ou.get("Id"), "name": name, "code": split_course(name)[0],
                        "opened": parse_ts(access.get("LastAccessed")), "ended": parse_ts(access.get("EndDate"))})
        paging = page.get("PagingInfo") or {}
        if not paging.get("HasMoreItems"):
            return out
        bookmark = paging.get("Bookmark")


def is_current(course: dict, feed_codes: set[str], prefs: dict[str, bool], now: datetime) -> bool:
    choice = prefs.get(course["code"])
    if choice is not None:  # the user decided (via /modules)
        return choice
    if course["ended"] and course["ended"] < now - timedelta(days=30):
        return False
    return course["code"] in feed_codes or bool(course["opened"] and course["opened"] > now - RECENTLY_OPENED)


def current_courses(client, feed_codes: set[str], now: datetime,
                    prefs: dict[str, bool] | None = None) -> list[dict]:
    """Courses that belong to this semester (see module docstring)."""
    prefs = prefs or {}
    return [c for c in enrolled_courses(client) if is_current(c, feed_codes, prefs, now)]


def _dated(due: datetime | None, end: datetime | None) -> tuple[datetime | None, str]:
    if due:
        return due, "due"
    if end:
        return end, "open_until"
    return None, "none"


def collect(client, feed_rows, base_url: str, now: datetime | None = None,
            prefs: dict[str, bool] | None = None):
    """Return (items, announcements, course names) for the current semester.

    `feed_rows`: what the calendar feed already gave us (link, title, module_code, due_at),
    so nothing is listed twice."""
    now = now or datetime.now(timezone.utc)
    in_feed_folders, in_feed_quizzes, in_feed_names, feed_codes = set(), set(), set(), set()
    for row in feed_rows:
        link = row["link"] or ""
        if m := re.search(r"[?&]db=(\d+)", link):
            in_feed_folders.add(int(m.group(1)))
        if m := re.search(r"[?&]qi=(\d+)", link):
            in_feed_quizzes.add(int(m.group(1)))
        in_feed_names.add((row["module_code"], _norm(row["title"])))
        due = parse_ts(row["due_at"])
        if due and due > now - timedelta(days=60):
            feed_codes.add(row["module_code"])

    items, news_found, names = [], [], []
    for course in current_courses(client, feed_codes, now, prefs):
        ou, code = course["id"], course["code"]
        _, module_name = split_course(course["name"])
        names.append(course["name"])

        for f in client.folders(ou):
            name = f.get("Name", "")
            if f.get("IsHidden") or SKIP_NAMES.search(name):
                continue
            if f.get("Id") in in_feed_folders or (code, _norm(name)) in in_feed_names:
                continue
            when, kind = _dated(parse_ts(f.get("DueDate")), parse_ts((f.get("Availability") or {}).get("EndDate")))
            if when and when < now - PAST_CUTOFF:
                continue
            items.append(ApiItem(f"api-folder-{ou}-{f.get('Id')}", code, module_name, name, "assignment",
                                 when, kind,
                                 f"{base_url}/d2l/lms/dropbox/user/folder_submit_files.d2l?db={f.get('Id')}&ou={ou}"))

        for q in client.quizzes(ou):
            name = q.get("Name", "")
            if q.get("IsActive") is False or SKIP_NAMES.search(name):
                continue
            if q.get("QuizId") in in_feed_quizzes or (code, _norm(name)) in in_feed_names:
                continue
            when, kind = _dated(parse_ts(q.get("DueDate")), parse_ts(q.get("EndDate")))
            if when and when < now - PAST_CUTOFF:
                continue
            items.append(ApiItem(f"api-quiz-{ou}-{q.get('QuizId')}", code, module_name, name, "quiz",
                                 when, kind,
                                 f"{base_url}/d2l/lms/quizzing/user/quiz_summary.d2l?qi={q.get('QuizId')}&ou={ou}"))

        for n in client.get(f"/d2l/api/le/{client.le}/{ou}/news/") or []:
            posted = parse_ts(n.get("StartDate") or n.get("CreatedDate"))
            if posted and posted < now - NEWS_WINDOW:
                continue
            text = f"{n.get('Title', '')} {(n.get('Body') or {}).get('Text', '')}"
            if DEADLINE_WORDS.search(text):
                news_found.append({"ext_id": f"{ou}-{n.get('Id')}", "module_code": code,
                                   "title": (n.get("Title") or "")[:120],
                                   "posted_at": posted.isoformat() if posted else None,
                                   "link": f"{base_url}/d2l/home/{ou}"})
    return items, news_found, names
