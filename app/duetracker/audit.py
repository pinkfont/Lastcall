"""Audit: what's in your POLITEMall courses that Lastcall doesn't track yet.

Read-only. Using your saved login, it lists every assignment folder and quiz in your
current courses, compares them with the deliverables Lastcall got from the calendar
feed, and counts announcements that mention deadlines. Nothing is changed or submitted.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from .parser import MODULE_RE

RECENT = timedelta(days=14)        # also report items that went overdue recently
NEWS_WINDOW = timedelta(days=30)
DEADLINE_WORDS = re.compile(r"\b(due|deadline|submit|submission|hand in|by \d)", re.IGNORECASE)


@dataclass
class Item:
    course: str
    kind: str            # assignment | quiz
    name: str
    due: str | None
    end: str | None
    status: str          # tracked | missing_due_in_calendar | no_due_date_end_only | no_dates | hidden
    note: str = ""


@dataclass
class Report:
    generated: str
    courses: list[str] = field(default_factory=list)
    items: list[Item] = field(default_factory=list)
    news: list[dict] = field(default_factory=list)  # {course, title, date}
    quiz_probe: list[dict] = field(default_factory=list)  # {course, quiz, result}

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for item in self.items:
            out[item.status] = out.get(item.status, 0) + 1
        return out


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").lower())


def _short(name: str) -> str:
    match = MODULE_RE.match(name or "")
    return match.group(1) if match else (name or "")[:30]


def current_courses(client, tracked_rows, now: datetime, prefs: dict | None = None) -> list[dict]:
    """This semester's courses only (same rule Lastcall uses when reading courses)."""
    from .courses import current_courses as pick
    codes = set()
    for row in tracked_rows:
        due = _parse(row["due_at"]) if "due_at" in row.keys() else None
        if due and due > now - timedelta(days=60):
            codes.add(row["module_code"])
    return [{"id": c["id"], "name": c["name"]} for c in pick(client, codes, now, prefs)]


def _quizzes(client, ou: int) -> list[dict]:
    out, path = [], f"/d2l/api/le/{client.le}/{ou}/quizzes/"
    while path:
        page = client.get(path) or {}
        out += page.get("Objects", [])
        nxt = page.get("Next")
        if nxt:
            parts = urlsplit(nxt)
            path = parts.path + (f"?{parts.query}" if parts.query else "")
        else:
            path = None
    return out


def classify(due: datetime | None, end: datetime | None, hidden: bool, tracked: bool) -> str:
    if tracked:
        return "tracked"
    if hidden:
        return "hidden"
    if due:
        return "missing_due_in_calendar"
    if end:
        return "no_due_date_end_only"
    return "no_dates"


def run_audit(client, tracked_rows, now: datetime | None = None) -> Report:
    """`tracked_rows`: deliverables Lastcall knows (uid, title, link, module_code)."""
    now = now or datetime.now(timezone.utc)
    tracked_folders, tracked_quizzes, tracked_names = set(), set(), set()
    for row in tracked_rows:
        link = row["link"] or ""
        if m := re.search(r"[?&]db=(\d+)", link):
            tracked_folders.add(int(m.group(1)))
        if m := re.search(r"[?&]qi=(\d+)", link):
            tracked_quizzes.add(int(m.group(1)))
        tracked_names.add((row["module_code"], _norm(row["title"])))

    report = Report(generated=now.isoformat(timespec="seconds"))
    for course in current_courses(client, tracked_rows, now):
        ou, cname = course["id"], course["name"]
        code = _short(cname)
        report.courses.append(cname)

        for folder in client.get(f"/d2l/api/le/{client.le}/{ou}/dropbox/folders/") or []:
            due = _parse(folder.get("DueDate"))
            end = _parse((folder.get("Availability") or {}).get("EndDate"))
            if (due or end) and (due or end) < now - RECENT:
                continue  # long past: not interesting
            tracked = folder.get("Id") in tracked_folders or (code, _norm(folder.get("Name"))) in tracked_names
            report.items.append(Item(code, "assignment", folder.get("Name", ""),
                                     due.isoformat() if due else None, end.isoformat() if end else None,
                                     classify(due, end, bool(folder.get("IsHidden")), tracked)))

        quizzes = _quizzes(client, ou)
        if hasattr(client, "has_completed_quiz"):
            for quiz in quizzes[:3]:  # can POLITEMall tell us whether you've done a quiz?
                try:
                    done = client.has_completed_quiz(ou, quiz.get("QuizId"))
                except Exception as exc:  # report, don't crash the audit
                    done = f"error: {exc.__class__.__name__}"
                report.quiz_probe.append({"course": code, "quiz": quiz.get("Name", ""), "result": done})

        for quiz in quizzes:
            due, end = _parse(quiz.get("DueDate")), _parse(quiz.get("EndDate"))
            if (due or end) and (due or end) < now - RECENT:
                continue
            tracked = quiz.get("QuizId") in tracked_quizzes or (code, _norm(quiz.get("Name"))) in tracked_names
            report.items.append(Item(code, "quiz", quiz.get("Name", ""),
                                     due.isoformat() if due else None, end.isoformat() if end else None,
                                     classify(due, end, not quiz.get("IsActive", True), tracked)))

        for news in client.get(f"/d2l/api/le/{client.le}/{ou}/news/") or []:
            date = _parse(news.get("StartDate") or news.get("CreatedDate"))
            if date and date < now - NEWS_WINDOW:
                continue
            text = f"{news.get('Title', '')} {(news.get('Body') or {}).get('Text', '')}"
            if DEADLINE_WORDS.search(text):
                report.news.append({"course": code, "title": news.get("Title", "")[:80],
                                    "date": date.date().isoformat() if date else ""})
    return report


LABELS = {
    "missing_due_in_calendar": "➕ Has a due date, but isn't in your calendar (Lastcall adds it)",
    "no_due_date_end_only": "➕ No due date, only an 'open until' date (shown as 'open until')",
    "no_dates": "📌 No dates at all (shown under 'No deadline set')",
    "hidden": "· Hidden by the lecturer (ignored)",
    "tracked": "✅ Already tracked by Lastcall",
}


def render(report: Report) -> str:
    counts = report.counts()
    lines = [f"Lastcall audit, {report.generated}", "",
             f"Courses checked: {len(report.courses)}",
             *(f"  - {c}" for c in report.courses), "",
             "Summary (assignments + quizzes, current and last 14 days):"]
    for status, label in LABELS.items():
        lines.append(f"  {counts.get(status, 0):>3}  {label}")
    for status in ("missing_due_in_calendar", "no_due_date_end_only", "no_dates"):
        group = [i for i in report.items if i.status == status]
        if group:
            lines += ["", LABELS[status]]
            for i in sorted(group, key=lambda x: (x.course, x.kind, x.name)):
                when = f"due {i.due[:10]}" if i.due else (f"until {i.end[:10]}" if i.end else "")
                lines.append(f"  [{i.course}] {i.kind}: {i.name}  {when}".rstrip())
    if report.quiz_probe:
        readable = [p for p in report.quiz_probe if p["result"] in (True, False)]
        verdict = ("YES: quiz completions can be detected" if readable
                   else "NO: Lastcall couldn't read quiz attempts")
        lines += ["", f"Quiz check: {verdict}"]
        for p in report.quiz_probe:
            shown = {True: "completed", False: "not attempted", None: "not readable"}.get(p["result"], p["result"])
            lines.append(f"  [{p['course']}] {p['quiz']}: {shown}")
    lines += ["", f"Announcements in the last 30 days that mention deadlines: {len(report.news)}"]
    lines += [f"  [{n['course']}] {n['date']}  {n['title']}" for n in report.news]
    return "\n".join(lines) + "\n"


def to_json(report: Report) -> str:
    return json.dumps({"generated": report.generated, "courses": report.courses,
                       "quiz_probe": report.quiz_probe,
                       "counts": report.counts(), "items": [asdict(i) for i in report.items],
                       "news": report.news}, indent=2, ensure_ascii=False)
