"""Google Calendar mirror, tested with a fake Google so no key or network is needed."""

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from duetracker import gcal
from duetracker.db import Store
from duetracker.parser import Deliverable

SGT = ZoneInfo("Asia/Singapore")
NOW = datetime(2026, 11, 26, 12, 0, tzinfo=SGT)
CAL = "abc@group.calendar.google.com"


class Resp:
    def __init__(self, code, text=""):
        self.status_code, self.text = code, text


class FakeGoogle:
    """Behaves like the events endpoint: PUT on an unknown id is 404, POST creates."""
    def __init__(self):
        self.events, self.calls, self.fail = {}, [], None

    def request(self, method, url, json=None, timeout=None):
        self.calls.append(method)
        assert "/abc%40group.calendar.google.com/events" in url
        if self.fail:
            return Resp(*self.fail)
        eid = url.split("/events")[1].strip("/")
        if method == "POST":
            self.events[json["id"]] = json
            return Resp(200)
        if eid not in self.events:
            return Resp(404)
        if method == "DELETE":
            del self.events[eid]
            return Resp(204)
        self.events[eid] = json
        return Resp(200)

    def titles(self):
        return sorted(e["summary"] for k, e in self.events.items() if k != gcal.MARKER_ID)


def item(uid, title, days=3, code="C999"):
    return Deliverable(uid=uid, module_code=code, module_name="Sample", title=title, kind="assignment",
                       due_at=NOW + timedelta(days=days), link="https://lms.example.edu/x")


@pytest.fixture
def env(tmp_path):
    store = Store(tmp_path / "t.db")
    uid = store.ensure_user("me", "x")
    google = FakeGoogle()
    yield store, uid, google, gcal.GoogleCalendar(CAL, "", session=google)
    store.close()


def test_sends_items_then_only_changes(env):
    store, uid, google, client = env
    store.sync(uid, [item("a", "One"), item("b", "Two"), item("old", "Ancient", days=-30)], NOW)
    assert gcal.push(store, uid, client, NOW).changed == 2
    assert google.titles() == ["C999: One", "C999: Two"]
    google.calls.clear()
    assert gcal.push(store, uid, client, NOW).changed == 0
    assert google.calls == []


def test_done_and_undo_change_the_title(env):
    store, uid, google, client = env
    store.sync(uid, [item("a", "One")], NOW)
    gcal.push(store, uid, client, NOW)
    row = store.get_by_uid(uid, "a")
    store.set_done(uid, row["id"], source="auto")
    gcal.push(store, uid, client, NOW)
    assert google.titles() == ["✓ C999: One"]
    store.set_done(uid, row["id"], done=False)
    gcal.push(store, uid, client, NOW)
    assert google.titles() == ["C999: One"]


def test_moved_renamed_removed_and_switched_off(env):
    store, uid, google, client = env
    store.sync(uid, [item("a", "One"), item("b", "Two"), item("c", "Three", code="X1")], NOW)
    gcal.push(store, uid, client, NOW)
    store.set_alias(uid, "C999", "Database")
    store.set_module_pref(uid, "X1", False)
    store.sync(uid, [item("a", "One", days=5), item("c", "Three", code="X1")], NOW)
    result = gcal.push(store, uid, client, NOW)
    assert google.titles() == ["Database: One"] and result.deleted == 2
    end = google.events[gcal.event_id("a")]["end"]["dateTime"]
    assert datetime.fromisoformat(end) == NOW + timedelta(days=5)
    store.set_module_pref(uid, "X1", None)  # back on: it returns
    gcal.push(store, uid, client, NOW)
    assert "X1: Three" in google.titles()


def test_marker_only_after_a_real_sync(env):
    store, uid, google, client = env
    gcal.push(store, uid, client, NOW)
    assert gcal.MARKER_ID not in google.events
    gcal.push(store, uid, client, NOW, check="expired")
    info = json.loads(google.events[gcal.MARKER_ID]["description"])
    assert info == {"synced": NOW.isoformat(), "submissions": "expired"}


def test_failure_is_retried_next_time_and_never_raises(env, monkeypatch):
    store, uid, google, client = env
    store.sync(uid, [item("a", "One")], NOW)
    monkeypatch.setattr(gcal, "from_settings", lambda s: client)
    google.fail = (403, "forbidden")
    assert "shared" in gcal.push_safely(store, uid, None, NOW, "ok")
    google.fail = None
    assert gcal.push_safely(store, uid, None, NOW, "ok") == "ok"
    assert google.titles() == ["C999: One"]


def test_event_ids_are_valid_for_google():
    assert set(gcal.event_id("any UID@example") + gcal.MARKER_ID) <= set("0123456789abcdefghijklmnopqrstuv")


def test_find_key_and_save_id(tmp_path):
    (tmp_path / "other.json").write_text('{"type": "something"}')
    assert gcal.find_key(tmp_path) is None
    (tmp_path / "proj-123.json").write_text('{"type": "service_account"}')
    assert gcal.find_key(tmp_path).name == "proj-123.json"
    env_file = tmp_path / ".env"
    env_file.write_text("API_KEY=k\n")
    gcal.save_calendar_id("one", env_file)
    gcal.save_calendar_id("two", env_file)
    text = env_file.read_text(encoding="utf-8")
    assert text.count("GOOGLE_CALENDAR_ID=") == 1 and "=two" in text and "API_KEY=k" in text


def test_setup_refuses_the_main_calendar(env, tmp_path, capsys):
    from types import SimpleNamespace
    store, uid, *_ = env
    key = tmp_path / "k.json"
    key.write_text('{"type": "service_account", "client_email": "robot@x"}')
    settings = SimpleNamespace(google_key_file=str(key), google_calendar_id="")
    assert gcal.setup(store, uid, settings, NOW, ask=lambda _: "me@gmail.com") == 1
    assert "main calendar" in capsys.readouterr().out


def test_tick_in_api_updates_calendar(env, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from duetracker.api import create_app
    from duetracker.config import Settings
    store, _, google, client = env
    settings = Settings(feed_source="x", db_path=str(tmp_path / "t.db"), user_name="me", timezone="Asia/Singapore",
                        politemall_url="https://lms.example.edu", session_dir=str(tmp_path), api_key="k")
    now = datetime.now(SGT)
    uid = store.ensure_user("me", "x")
    store.sync(uid, [Deliverable("a", "C999", "Sample", "One", "assignment", now + timedelta(days=2), None)], now)
    monkeypatch.setattr(gcal, "from_settings", lambda s: client)
    api = TestClient(create_app(settings, run_scheduler=False))
    row = store.get_by_uid(uid, "a")
    assert api.post(f"/deliverables/{row['id']}/done", headers={"X-API-Key": "k"}).status_code == 200
    assert google.titles() == ["✓ C999: One"]
