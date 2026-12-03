"""Reading courses directly: current-semester filter, open-until / no-deadline items,
quizzes, announcements, storage and how the bot shows them."""

import asyncio
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from duetracker.courses import ApiItem, collect
from duetracker.db import Store
from duetracker.parser import Deliverable
from duetracker.service import apply_course_data
from duetracker.telegram_bot import alerts_message, due_list

NOW = datetime(2026, 12, 3, 8, 0, tzinfo=timezone.utc)
SGT = ZoneInfo("Asia/Singapore")
iso = lambda d: (NOW + timedelta(days=d)).isoformat().replace("+00:00", "Z")
BASE = "https://lms.example.edu"


class FakeClient:
    le, lp = "1.80", "1.50"

    def __init__(self):
        self.routes = {
            "/d2l/api/lp/1.50/enrollments/myenrollments/?orgUnitTypeId=3": {"PagingInfo": {}, "Items": [
                {"OrgUnit": {"Id": 1, "Name": "C207 Database Systems"}, "Access": {}},                 # in feed
                {"OrgUnit": {"Id": 2, "Name": "C206 Software Development Process"},
                 "Access": {"LastAccessed": iso(-3)}},                                                  # opened recently
                {"OrgUnit": {"Id": 3, "Name": "B0001F Social and Emotional Learning"},
                 "Access": {"LastAccessed": iso(-300)}},                                                # old module
                {"OrgUnit": {"Id": 4, "Name": "G999 Pinned Module"}, "Access": {}},                     # user turned on
                {"OrgUnit": {"Id": 5, "Name": "G121 Innovation and Practice"},
                 "Access": {"LastAccessed": iso(-30)}},                                                 # opened a month ago
            ]},
            "/d2l/api/le/1.80/1/news/": [{"Id": 7, "Title": "Graded assignment: submit by Fri", "StartDate": iso(-2)},
                                         {"Id": 8, "Title": "Welcome", "StartDate": iso(-2)}],
        }
        self.folder_data = {
            1: [{"Id": 10, "Name": "Week 6 Deliverables", "DueDate": iso(3)},           # already in feed
                {"Id": 11, "Name": "Capstone Proposal", "DueDate": iso(8)},              # due, not in feed
                {"Id": 12, "Name": "Lesson 11 Task", "Availability": {"EndDate": iso(40)}},  # open until
                {"Id": 13, "Name": "CA1 Annotated Sample – For Reference"},              # skipped
                {"Id": 14, "Name": "Hidden one", "IsHidden": True},
                {"Id": 15, "Name": "Ancient", "DueDate": iso(-60)}],
            2: [{"Id": 20, "Name": "L09 Case Study: GreenCart Submission"}],              # no dates
            3: [{"Id": 30, "Name": "SEL Lesson 12 Worksheet"}],
            4: [],
            5: [{"Id": 50, "Name": "L04 Individual Submission"}],
        }
        self.quiz_data = {1: [{"QuizId": 5, "Name": "Week 8 Quiz", "DueDate": None, "EndDate": iso(4)}],
                          2: [{"QuizId": 6, "Name": "DevOps Essentials"},
                              {"QuizId": 9, "Name": "Inactive", "IsActive": False}], 3: [], 4: [], 5: []}

    def get(self, path):
        return self.routes.get(path)

    def folders(self, ou):
        return self.folder_data[ou]

    def quizzes(self, ou):
        return self.quiz_data[ou]


FEED_ROWS = [{"link": f"{BASE}/d2l/lms/dropbox/user/folder_submit_files.d2l?db=10&ou=1",
              "title": "Week 6 Deliverables", "module_code": "C207", "due_at": iso(3)}]


@pytest.fixture
def collected():
    return collect(FakeClient(), FEED_ROWS, BASE, NOW, prefs={"G999": True})


def test_only_current_courses(collected):
    _, _, names = collected
    # C207: calendar deadlines · C206: opened 3 days ago · G999: user turned it on
    # B0001F (opened 300 days ago) and G121 (opened 30 days ago) are left out
    assert names == ["C207 Database Systems", "C206 Software Development Process", "G999 Pinned Module"]


def test_user_can_switch_a_module_off_or_on():
    _, _, names = collect(FakeClient(), FEED_ROWS, BASE, NOW, prefs={"C206": False, "G121": True})
    assert names == ["C207 Database Systems", "G121 Innovation and Practice"]


def test_items_and_date_kinds(collected):
    items, _, _ = collected
    got = {(i.module_code, i.title): (i.kind, i.date_kind) for i in items}
    assert got == {
        ("C207", "Capstone Proposal"): ("assignment", "due"),
        ("C207", "Lesson 11 Task"): ("assignment", "open_until"),
        ("C207", "Week 8 Quiz"): ("quiz", "open_until"),
        ("C206", "L09 Case Study: GreenCart Submission"): ("assignment", "none"),
        ("C206", "DevOps Essentials"): ("quiz", "none"),
    }
    capstone = next(i for i in items if i.title == "Capstone Proposal")
    assert "db=11&ou=1" in capstone.link and capstone.uid == "api-folder-1-11"


def test_announcements(collected):
    _, news, _ = collected
    assert [(n["module_code"], n["title"]) for n in news] == [("C207", "Graded assignment: submit by Fri")]


def test_item_roundtrip():
    item = ApiItem("u", "C1", "M", "T", "quiz", NOW, "due", "l")
    assert ApiItem.from_dict(item.to_dict()) == item


# ---- storage ------------------------------------------------------------------------

@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.db")
    yield s
    s.close()


def _items(*titles_kinds):
    out = []
    for n, (title, date_kind) in enumerate(titles_kinds):
        due = None if date_kind == "none" else NOW + timedelta(days=5)
        out.append(ApiItem(f"api-folder-1-{n}", "C206", "SDP", title, "assignment", due, date_kind, "l"))
    return out


def test_first_run_is_silent_then_new_items_alert(store):
    uid = store.ensure_user("me", "x")
    assert apply_course_data(store, uid, _items(("A", "none")), [], NOW) == []
    assert store.pending_notifications(uid) == []
    new = apply_course_data(store, uid, _items(("A", "none"), ("B", "due")), [], NOW)
    assert [i.title for i in new] == ["B"]
    assert [n["kind"] for n in store.pending_notifications(uid)] == ["new"]


def test_feed_sync_keeps_api_items_and_api_removal_works(store):
    uid = store.ensure_user("me", "x")
    apply_course_data(store, uid, _items(("A", "none"), ("B", "open_until")), [], NOW)
    feed_item = Deliverable("f1", "C207", "DB", "Week 6", "assignment", NOW + timedelta(days=2), None)
    store.sync(uid, [feed_item], NOW)                         # feed sync must not remove API items
    assert [r["title"] for r in store.undated(uid)] == ["A"]
    apply_course_data(store, uid, _items(("B", "open_until")), [], NOW)   # "A" deleted by lecturer
    assert store.undated(uid) == []


def test_undated_items_in_pickers_but_not_due_lists(store):
    uid = store.ensure_user("me", "x")
    apply_course_data(store, uid, _items(("No date", "none"), ("Open", "open_until")), [], NOW)
    upcoming = [r["title"] for r in store.upcoming(uid, NOW, NOW + timedelta(days=30))]
    assert upcoming == ["Open"]
    picker = [r["title"] for r in store.open_items(uid, NOW - timedelta(days=7), NOW + timedelta(days=30))]
    assert set(picker) == {"No date", "Open"}


def test_announcements_first_silent_then_pending(store):
    uid = store.ensure_user("me", "x")
    old = [{"ext_id": "1-1", "module_code": "C207", "title": "Old", "posted_at": None, "link": None}]
    assert store.add_announcements(uid, old) == 0 and store.pending_announcements(uid) == []
    new = old + [{"ext_id": "1-2", "module_code": "C207", "title": "Submit CA2 by 5 Dec",
                  "posted_at": NOW.isoformat(), "link": "https://x/home/1"}]
    assert store.add_announcements(uid, new) == 1
    pending = store.pending_announcements(uid)
    assert [a["title"] for a in pending] == ["Submit CA2 by 5 Dec"]
    assert store.ack_announcement(uid, pending[0]["id"]) and store.pending_announcements(uid) == []


# ---- display ------------------------------------------------------------------------

def _row(title, date_kind, days=5):
    due = "9999-12-31T23:59:59+00:00" if date_kind == "none" else (NOW + timedelta(days=days)).isoformat()
    return {"module": "C206", "title": title, "due_at": due, "date_kind": date_kind, "link": "l"}


def test_due_lists_show_open_until_and_no_deadline():
    items = [_row("Lesson 11 Task", "open_until")]
    undated = [_row("L09 Case Study", "none"), _row("Reflection Journal", "none")]
    week = due_list(items, 7, SGT, NOW, undated)
    assert "open until" in week and "📌 2 more with no deadline set (see 📅 Due 30)" in week
    month = due_list(items, 30, SGT, NOW, undated, show_undated=True)
    assert "📌 <b>No deadline set (2)</b>" in month and "L09 Case Study" in month


def test_possible_deadline_section_in_alerts():
    anns = [{"id": 1, "module": "C207", "title": "Graded Assignment", "posted_at": NOW.isoformat(),
             "link": "https://x/d2l/home/1"}]
    text, markup = alerts_message([], SGT, NOW, anns)
    assert "<b>⚠️ Possible deadline (1)</b>" in text and "Graded Assignment" in text
    assert markup["inline_keyboard"][0][0]["url"] == "https://x/d2l/home/1"


# ---- laptop push (server mode) ------------------------------------------------------

def test_laptop_pushes_items_and_announcements(tmp_path):
    from fastapi.testclient import TestClient
    from duetracker.api import create_app
    from duetracker.config import Settings
    s = Settings(feed_source="x", db_path=str(tmp_path / "t.db"), user_name="me", timezone="Asia/Singapore",
                 politemall_url=BASE, session_dir=str(tmp_path / ".s"), api_key="k", submission_check="remote")
    c, H = TestClient(create_app(s, run_scheduler=False)), {"X-API-Key": "k"}
    item = ApiItem("api-folder-2-20", "C206", "SDP", "L09 Case Study", "assignment", None, "none", "l").to_dict()
    ann = {"ext_id": "1-7", "module_code": "C207", "title": "Submit by Fri", "posted_at": None, "link": None}
    c.post("/submissions", headers=H, json={"uids": [], "items": [item], "announcements": [ann]})
    assert [d["title"] for d in c.get("/undated", headers=H).json()] == ["L09 Case Study"]
    assert c.get("/announcements", headers=H).json() == []          # first push is silent
    ann2 = dict(ann, ext_id="1-8", title="New CA brief")
    r = c.post("/submissions", headers=H, json={"uids": ["api-folder-2-20"], "items": [item],
                                               "announcements": [ann, ann2]}).json()
    assert r["marked_done"] == ["C206 L09 Case Study"]
    assert [a["title"] for a in c.get("/announcements", headers=H).json()] == ["New CA brief"]
    assert c.get("/undated", headers=H).json() == []                # done now



def test_switched_off_module_disappears_everywhere(store):
    uid = store.ensure_user("me", "x")
    apply_course_data(store, uid, _items(("Undated", "none"), ("Open", "open_until")), [], NOW)
    feed = Deliverable("f1", "C207", "DB", "Week 6", "assignment", NOW + timedelta(days=2), None)
    store.sync(uid, [feed], NOW)
    store.add_notification(uid, store.get_by_uid(uid, "f1")["id"], "remind_1d")
    store.set_module_pref(uid, "C206", False)
    assert store.undated(uid) == []
    assert [r["title"] for r in store.upcoming(uid, NOW, NOW + timedelta(days=30))] == ["Week 6"]
    assert all(r["module_code"] == "C207" for r in store.open_items(uid, NOW, NOW + timedelta(days=30)))
    store.set_module_pref(uid, "C207", False)
    assert store.pending_notifications(uid) == []            # no alerts for switched-off modules
    store.set_module_pref(uid, "C207", None)                 # back to automatic
    assert len(store.pending_notifications(uid)) == 1
