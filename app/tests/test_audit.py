"""Audit logic with a fake POLITEMall client (no browser, no network)."""

from datetime import datetime, timedelta, timezone

from duetracker.audit import classify, render, run_audit

NOW = datetime(2026, 12, 3, 8, 0, tzinfo=timezone.utc)
iso = lambda d: (NOW + timedelta(days=d)).isoformat().replace("+00:00", "Z")


class FakeClient:
    le, lp = "1.80", "1.50"
    routes = {
        "/d2l/api/lp/1.50/enrollments/myenrollments/?orgUnitTypeId=3": {"PagingInfo": {"HasMoreItems": False}, "Items": [
            {"OrgUnit": {"Id": 1, "Name": "C207 Database Systems"}, "Access": {"CanAccess": True, "IsActive": True}},
            {"OrgUnit": {"Id": 9, "Name": "C111 Old"}, "Access": {"CanAccess": True, "EndDate": iso(-100)}}]},
        "/d2l/api/le/1.80/1/dropbox/folders/": [
            {"Id": 10, "Name": "Week 6 Deliverables", "DueDate": iso(3)},
            {"Id": 11, "Name": "Capstone Proposal", "DueDate": iso(8)},
            {"Id": 12, "Name": "Reflection Journal", "Availability": {"EndDate": iso(5)}},
            {"Id": 15, "Name": "Ancient", "DueDate": iso(-60)}],
        "/d2l/api/le/1.80/1/quizzes/": {"Objects": [{"QuizId": 5, "Name": "Quiz A", "DueDate": iso(2)}]},
        "/d2l/api/le/1.80/1/news/": [{"Title": "Submit CA2 by Friday", "StartDate": iso(-1)},
                                     {"Title": "Due last term", "StartDate": iso(-90)}],
    }

    def get(self, path):
        return self.routes.get(path)


def test_audit_finds_untracked_items():
    tracked = [{"uid": "a", "title": "Week 6 Deliverables", "module_code": "C207",
                "link": "https://x/d2l/lms/dropbox/user/folder_submit_files.d2l?ou=1&db=10", "due_at": iso(3)}]
    report = run_audit(FakeClient(), tracked, NOW)
    by_name = {i.name: i.status for i in report.items}
    assert by_name == {"Week 6 Deliverables": "tracked", "Capstone Proposal": "missing_due_in_calendar",
                       "Reflection Journal": "no_due_date_end_only", "Quiz A": "missing_due_in_calendar"}
    assert report.courses == ["C207 Database Systems"]          # old course skipped
    assert [n["title"] for n in report.news] == ["Submit CA2 by Friday"]
    text = render(report)
    assert "[C207] assignment: Capstone Proposal" in text and "Ancient" not in text


def test_classify():
    d = NOW
    assert classify(d, None, False, True) == "tracked"
    assert classify(d, None, True, False) == "hidden"
    assert classify(None, d, False, False) == "no_due_date_end_only"
    assert classify(None, None, False, False) == "no_dates"


def test_quiz_probe_reports_readability():
    class Probing(FakeClient):
        def has_completed_quiz(self, ou, quiz_id):
            return None  # POLITEMall refuses

    tracked = [{"uid": "a", "title": "x", "module_code": "C207", "link": "", "due_at": iso(3)}]
    report = run_audit(Probing(), tracked, NOW)
    assert report.quiz_probe == [{"course": "C207", "quiz": "Quiz A", "result": None}]
    assert "Quiz check: NO" in render(report)
