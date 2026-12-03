"""One-off diagnostics for building semester detection and quiz detection.

Read-only. Saves to data/audit_probe.txt:
  1. for every enrolled course: the semester/dates POLITEMall reports for it
  2. the visible text of one completed quiz's summary page and the course's quiz list page
"""

from __future__ import annotations

import json

from .courses import split_course


def _safe_get(client, path: str):
    """Like client.get, but a refusal (which POLITEMall may send as a login page) is
    recorded instead of stopping the probe."""
    try:
        return client.get(path)
    except Exception as exc:
        return {"_unreadable": exc.__class__.__name__}


def _enrolled(client) -> list[dict]:
    out, bookmark = [], None
    while True:
        path = f"/d2l/api/lp/{client.lp}/enrollments/myenrollments/?orgUnitTypeId=3"
        if bookmark:
            path += f"&bookmark={bookmark}"
        page = client.get(path) or {}
        out += page.get("Items", [])
        paging = page.get("PagingInfo") or {}
        if not paging.get("HasMoreItems"):
            return out
        bookmark = paging.get("Bookmark")


def content_section(client) -> list[str]:
    """What POLITEMall's content-completion API shows for each current course."""
    from datetime import datetime, timezone
    from .courses import current_courses
    lines = ["", "== 3. Content items (e-learning) and what POLITEMall counts as completed =="]
    try:
        courses = current_courses(client, set(), datetime.now(timezone.utc), {})
    except Exception as exc:
        return lines + [f"could not list courses: {exc.__class__.__name__}: {exc}"]
    for course in courses:
        ou, name = course["id"], course["name"]
        try:
            items = client.content_items(ou, completed=False)
            done = client.content_items(ou, completed=True)
        except Exception as exc:
            lines.append(f"{name}: error {exc.__class__.__name__}: {exc}")
            continue
        if items is None and done is None:
            lines.append(f"{name}: not readable")
            continue
        lines.append(f"{name}: {len(items or [])} scheduled, {len(done or [])} completed")
        for it in (items or [])[:25]:
            lines.append("   - " + json.dumps({k: it.get(k) for k in (
                "ItemName", "ItemType", "ActivityType", "CompletionType", "DueDate", "DateCompleted")},
                ensure_ascii=False))
        for it in (done or [])[:25]:
            lines.append("   ✓ " + json.dumps({k: it.get(k) for k in ("ItemName", "DateCompleted")}, ensure_ascii=False))
    return lines


def run_probe(client, quiz_course: str = "C206", quiz_name: str = "DevOps Essentials") -> str:
    lines = ["== 1. Semester info per course =="]
    target_ou = None
    for entry in _enrolled(client):
        ou = (entry.get("OrgUnit") or {})
        ou_id, name = ou.get("Id"), ou.get("Name", "")
        if split_course(name)[0] == quiz_course:
            target_ou = ou_id
        offering = _safe_get(client, f"/d2l/api/lp/{client.lp}/courses/{ou_id}") or {}
        parents = _safe_get(client, f"/d2l/api/lp/{client.lp}/orgstructure/{ou_id}/parents/") or []
        if isinstance(parents, dict):  # unreadable
            parent_info = [f"unreadable ({parents.get('_unreadable')})"]
        else:
            parent_info = [f"{(p.get('Type') or {}).get('Code')}:{p.get('Name')}" for p in parents if isinstance(p, dict)]
        lines.append(json.dumps({
            "course": name,
            "offering_readable": "_unreadable" not in offering,
            "semester": (offering.get("Semester") or {}).get("Name") if isinstance(offering, dict) else None,
            "offering_start": offering.get("StartDate") if isinstance(offering, dict) else None,
            "offering_end": offering.get("EndDate") if isinstance(offering, dict) else None,
            "access": {k: (entry.get("Access") or {}).get(k) for k in ("StartDate", "EndDate", "LastAccessed", "IsActive")},
            "parents": parent_info,
        }, ensure_ascii=False))

    lines += content_section(client)
    lines += ["", f"== 2. Quiz pages ({quiz_course} / {quiz_name}) =="]
    if target_ou is None:
        lines.append(f"Course {quiz_course} not found")
        return "\n".join(lines) + "\n"
    quiz = next((q for q in client.quizzes(target_ou) if q.get("Name") == quiz_name), None)
    if quiz is None:
        lines.append(f"Quiz '{quiz_name}' not found; quizzes: {[q.get('Name') for q in client.quizzes(target_ou)]}")
    else:
        qi = quiz.get("QuizId")
        for label, path in (  # normal pages, read as you'd see them in your browser
            ("quiz summary page", f"/d2l/lms/quizzing/user/quiz_summary.d2l?qi={qi}&ou={target_ou}"),
            ("quiz submissions page", f"/d2l/lms/quizzing/user/quiz_submissions.d2l?qi={qi}&ou={target_ou}"),
            ("course quiz list page", f"/d2l/lms/quizzing/user/quizzes_list.d2l?ou={target_ou}"),
        ):
            try:
                status, text = client.page_text(path)
            except Exception as exc:
                status, text = "error", f"{exc.__class__.__name__}: {exc}"
            lines += ["", f"--- {label} (HTTP {status}) ---", text[:3000]]
    return "\n".join(lines) + "\n"
