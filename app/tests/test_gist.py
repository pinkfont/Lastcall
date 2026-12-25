"""GitHub Gist upload, tested with a fake GitHub so no key or network is needed."""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from duetracker import config, gist
from duetracker.db import Store
from duetracker.parser import Deliverable

SGT = ZoneInfo("Asia/Singapore")
NOW = datetime(2026, 11, 26, 12, 0, tzinfo=SGT)
KEY = "github_pat_abc123"


class FakeGitHub:
    def __init__(self):
        self.files, self.calls, self.fail, self.public = {}, [], None, False

    def request(self, method, url, json=None, timeout=None, headers=None):
        self.calls.append(method)
        assert headers["Authorization"] == f"Bearer {KEY}"
        status = self.fail or 200
        gid = url.rsplit("/", 1)[1] if method != "POST" else "g1"
        if not self.fail:
            if method == "DELETE":
                self.files.pop(gid, None)
            else:
                assert method == "PATCH" or json["public"] is False
                self.files[gid] = json["files"]["lastcall.json"]["content"]
        return SimpleNamespace(status_code=status, json=lambda: {"id": gid, "public": self.public})

    def data(self):
        return json.loads(self.files["g1"])


def item(uid, title, days=3, code="C999"):
    return Deliverable(uid=uid, module_code=code, module_name="Sample", title=title, kind="assignment",
                       due_at=NOW + timedelta(days=days), link="https://lms.example.edu/secret-link")


@pytest.fixture
def env(tmp_path):
    store = Store(tmp_path / "t.db")
    uid = store.ensure_user("My Name", "https://lms.example.edu/feed?token=TOPSECRET")
    github = FakeGitHub()
    yield store, uid, github, gist.GistClient(KEY, session=github)
    store.close()


def test_uploads_only_what_the_widget_needs(env):
    store, uid, github, client = env
    store.sync(uid, [item("uid-1@lms", "One"), item("far", "Far", days=90), item("old", "Old", days=-30)], NOW)
    store.set_alias(uid, "C999", "Database")
    assert gist.push(store, uid, client, "g1", NOW, check="ok")
    data = github.data()
    assert [(i["module"], i["title"], i["done"]) for i in data["items"]] == [("Database", "One", False)]
    assert data["synced"] == NOW.isoformat() and data["submissions"] == "ok"
    assert set(data["items"][0]) == {"id", "module", "title", "due", "done", "closes"}
    for private in ("My Name", "TOPSECRET", "lms.example.edu", "uid-1", KEY):
        assert private not in github.files["g1"]


def test_quick_upload_only_when_changed_and_keeps_sync_time(env):
    store, uid, github, client = env
    store.sync(uid, [item("a", "One")], NOW)
    gist.push(store, uid, client, "g1", NOW, check="ok")
    later = NOW + timedelta(minutes=30)
    assert not gist.push(store, uid, client, "g1", later)
    store.set_done(uid, store.get_by_uid(uid, "a")["id"])
    assert gist.push(store, uid, client, "g1", later)
    assert github.data()["items"][0]["done"] and github.data()["synced"] == NOW.isoformat()


def test_failure_never_raises_and_is_retried(env, monkeypatch):
    store, uid, github, client = env
    store.sync(uid, [item("a", "One")], NOW)
    monkeypatch.setattr(gist, "GistClient", lambda token: client)
    settings = SimpleNamespace(gist_token=KEY, gist_id="g1")
    for code, word in ((401, "expired"), (403, "Gists"), (404, "find"), (500, "500")):
        github.fail = code
        answer = gist.push_safely(store, uid, settings, NOW, "ok")
        assert word in answer and KEY not in answer
    github.fail = None
    assert gist.push_safely(store, uid, settings, NOW) == "ok"
    assert github.data()["items"][0]["title"] == "One"


def test_off_without_setup(env):
    store, uid, github, _ = env
    assert gist.push_safely(store, uid, SimpleNamespace(gist_token="", gist_id=""), NOW) == "off"


def test_setup_makes_one_secret_gist_and_saves_it(env, monkeypatch, capsys):
    store, uid, github, client = env
    saved = {}
    monkeypatch.setattr(gist, "save_setting", lambda name, value, comment="": saved.update({name: value}))
    run = lambda s, typed: gist.setup(store, uid, s, NOW, ask=lambda _: typed, client_for=lambda t: client)  # noqa: E731
    assert run(SimpleNamespace(gist_token="", gist_id=""), "hello") == 1 and not github.calls
    assert run(SimpleNamespace(gist_token="", gist_id=""), KEY) == 0
    assert saved == {"GIST_ID": "g1", "GIST_TOKEN": KEY}
    assert run(SimpleNamespace(gist_token=KEY, gist_id="g1"), "") == 0  # Enter keeps the key, same Gist
    assert github.calls == ["POST", "PATCH"]
    assert KEY not in capsys.readouterr().out


def test_a_public_gist_is_deleted_again(env):
    store, uid, github, client = env
    github.public = True
    with pytest.raises(gist.GistError):
        client.create("{}")
    assert github.files == {}


def test_save_setting_leaves_other_lines(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("API_KEY=k\nGIST_ID=old\n")
    config.save_setting("GIST_ID", "new", env_file=env_file)
    config.save_setting("GIST_TOKEN", KEY, env_file=env_file)
    assert env_file.read_text() == f"API_KEY=k\nGIST_ID=new\nGIST_TOKEN={KEY}\n"


def test_tick_in_api_updates_gist(env, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from duetracker.api import create_app
    from duetracker.config import Settings
    store, _, github, client = env
    monkeypatch.setattr(gist, "GistClient", lambda token: client)
    settings = Settings(feed_source="x", db_path=str(tmp_path / "t.db"), user_name="me", timezone="Asia/Singapore",
                        politemall_url="https://lms.example.edu", session_dir=str(tmp_path), api_key="k",
                        gist_token=KEY, gist_id="g1")
    now = datetime.now(SGT)
    uid = store.ensure_user("me", "x")
    store.sync(uid, [Deliverable("a", "C999", "Sample", "One", "assignment", now + timedelta(days=2), None)], now)
    api = TestClient(create_app(settings, run_scheduler=False))
    row = store.get_by_uid(uid, "a")
    assert api.post(f"/deliverables/{row['id']}/done", headers={"X-API-Key": "k"}).status_code == 200
    assert github.data()["items"][0]["done"] is True
