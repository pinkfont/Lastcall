"""A broken feed: deadlines are kept, and the owner is told once."""

import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
import requests

from duetracker import fetcher, service
from duetracker.db import Store
from duetracker.fetcher import FeedError
from duetracker.parser import Deliverable
from duetracker.telegram_bot import FEED_WARNINGS, Bot
from tests.test_api import ics
from tests.test_bot import OWNER, run, world  # noqa: F401  (world is a fixture)

SGT = ZoneInfo("Asia/Singapore")
NOW = datetime(2026, 12, 28, 12, 0, tzinfo=SGT)


def item(uid, days=5):
    return Deliverable(uid, "C999", "Sample", f"Task {uid}", "assignment", NOW + timedelta(days=days), None)


@pytest.fixture
def db(tmp_path):
    store = Store(tmp_path / "t.db")
    yield store, store.ensure_user("me", "x")
    store.close()


def titles(store, uid):
    return {r["uid"] for r in store.upcoming(uid, NOW)}


# ---- keeping deadlines ----------------------------------------------------------

def test_empty_feed_keeps_everything(db):
    store, uid = db
    store.sync(uid, [item("a"), item("old", -30)], NOW)
    result = store.sync(uid, [], NOW)
    assert result.suspect and not result.removed and titles(store, uid) == {"a"}


def test_empty_feed_is_fine_for_a_new_user(db):
    store, uid = db
    assert not store.sync(uid, [], NOW).suspect


def test_most_vanishing_keeps_them_but_saves_what_is_there(db):
    store, uid = db
    store.sync(uid, [item(c) for c in "abcde"], NOW)
    result = store.sync(uid, [item("a", 9), item("new")], NOW)
    assert result.suspect and not result.removed
    assert titles(store, uid) == set("abcde") | {"new"}
    assert [d.uid for d, _ in result.rescheduled] == ["a"] and [d.uid for d in result.new] == ["new"]


@pytest.mark.parametrize("before, after", [("abcde", "abc"), ("abcdef", "abc"), ("ab", "z")])
def test_ordinary_deletions_still_apply(db, before, after):
    store, uid = db
    store.sync(uid, [item(c) for c in before], NOW)
    assert not store.sync(uid, [item(c) for c in after], NOW).suspect
    assert titles(store, uid) == set(after)


def test_same_work_with_new_uids_is_not_a_fault(db):
    store, uid = db
    store.sync(uid, [item(c) for c in "abcd"], NOW)
    assert not store.sync(uid, [item(c) for c in "wxyz"], NOW).suspect
    assert titles(store, uid) == set("wxyz")


def test_deadlines_passing_is_not_a_fault(db):
    store, uid = db
    items = [item(c, 1) for c in "abcd"] + [item("e", 20)]
    store.sync(uid, items, NOW)
    assert not store.sync(uid, items, NOW + timedelta(days=2)).suspect


def test_completing_the_missing_ones_clears_the_fault(db):
    store, uid = db
    store.sync(uid, [item(c) for c in "abcde"], NOW)
    assert store.sync(uid, [item("a")], NOW).suspect
    for c in "bcde":
        store.set_done(uid, store.get_by_uid(uid, c)["id"], done=True)
    assert not store.sync(uid, [item("a")], NOW).suspect


# ---- recording failures ---------------------------------------------------------

class Resp:
    def __init__(self, status=200, text=""):
        self.status_code, self.text, self.url, self.headers, self.history = status, text, "https://x", {}, []


@pytest.mark.parametrize("resp, reason", [
    (Resp(403), "link"), (Resp(503), "unreachable"), (Resp(200, "<html>Sign in</html>"), "link"),
    (requests.ConnectionError(), "unreachable"),
    (Resp(200, "BEGIN:VCALENDAR\r\nSecret Module title\r\n"), "unreadable"),
])
def test_failures_are_recorded_with_a_reason_and_cleared(db, monkeypatch, tmp_path, resp, reason):
    store, uid = db

    def get(*a, **k):
        if isinstance(resp, Exception):
            raise resp
        return resp
    monkeypatch.setattr(fetcher.requests, "get", get)
    monkeypatch.setattr(fetcher, "DEBUG_FILE", tmp_path / "debug.txt")
    for hours in (0, 2):
        with pytest.raises(FeedError) as err:
            service.sync_user(store, uid, "https://x/feed?token=abc", "Asia/Singapore", NOW + timedelta(hours=hours))
        assert "abc" not in str(err.value) and "Secret" not in str(err.value)
    assert store.feed_health(uid) == {"fails": 2, "since": NOW.isoformat(), "warned": None, "reason": reason}

    good = tmp_path / "ok.ics"
    good.write_text(ics([("u", "One", NOW + timedelta(days=2))]), encoding="utf-8")
    service.sync_user(store, uid, str(good), "Asia/Singapore", NOW)
    assert store.feed_health(uid) is None


def test_a_new_cause_after_unreachable_is_worth_a_second_warning(db):
    store, uid = db
    warned = []
    for reason in ("unreachable", "unreachable", "link", "unreachable", "link"):
        store.feed_failed(uid, reason, NOW)
        warned.append(store.feed_health(uid)["warned"])
        store.feed_warned(uid)
    assert warned == [None, "unreachable", None, "link", "link"]  # flapping never repeats it


def test_reminders_continue_while_the_feed_is_broken(db, tmp_path):
    store, uid = db
    store.sync(uid, [item("a", 1)], NOW - timedelta(days=9))
    with pytest.raises(FeedError):
        service.run_sync_job(store, uid, str(tmp_path / "missing.ics"), "Asia/Singapore", NOW)
    assert [n["kind"] for n in store.pending_notifications(uid)] == ["remind_1d"]


# ---- the warning ----------------------------------------------------------------

class FakeApi:
    def __init__(self, reason="link", fails=3, hours=4.0, mode="local", back_online=False):
        self.feed = {"reason": reason, "fails": fails, "warned": None,
                     "since": (datetime.now(SGT) - timedelta(hours=hours)).isoformat()}
        self.mode, self.back_online, self.syncs = mode, back_online, 0

    async def status(self):
        return {"mode": self.mode, "feed": self.feed}

    async def sync(self):
        self.syncs += 1
        if self.back_online:
            self.feed = None
            return {}
        raise httpx.ConnectError("502")

    async def feed_warned(self):
        self.feed["warned"] = self.feed["reason"]


def warn(api, times=2):
    sent = []

    class Tg:
        async def send(self, chat_id, text, markup=None):
            sent.append(text)
    bot = Bot(Tg(), api)
    bot.owner = 1
    for _ in range(times):
        asyncio.run(bot.warn_if_feed_broken())
    return sent


@pytest.mark.parametrize("reason", list(FEED_WARNINGS))
def test_warns_once_for_every_reason(reason):
    sent = warn(FakeApi(reason))
    assert len(sent) == 1 and "{" not in sent[0]


def test_brief_problems_stay_quiet():
    assert warn(FakeApi(fails=2)) == []            # two bad syncs
    assert warn(FakeApi(fails=9, hours=0.1)) == []  # tapping Sync again and again


def test_reconnecting_laptop_checks_again_before_warning():
    api = FakeApi("unreachable", back_online=True)
    assert warn(api) == [] and api.syncs == 1


def test_server_mode_names_the_server_settings_file():
    assert "deploy/server.env" in warn(FakeApi(mode="remote"))[0]


def test_whole_path_through_the_real_api(world, tmp_path):  # noqa: F811
    feed = tmp_path / "feed.ics"
    good = feed.read_text(encoding="utf-8")

    async def fail_three_times(bot):
        for _ in range(3):
            with pytest.raises(httpx.HTTPStatusError):
                await bot.api.sync()

    async def scenario(bot, tg):
        later = datetime.now(SGT) + timedelta(hours=5)
        bot.now = lambda: later
        tg.sent.clear()
        feed.write_text("<html>", encoding="utf-8")
        await fail_three_times(bot)
        await bot.warn_if_feed_broken()
        await bot.warn_if_feed_broken()
        assert [m["chat_id"] for m in tg.sent] == [OWNER] and "FEED_URL" in tg.sent[0]["text"]
        feed.write_text(good, encoding="utf-8")   # fixed, then broken again: a new warning
        await bot.api.sync()
        assert (await bot.api.status())["feed"] is None
        feed.write_text("<html>", encoding="utf-8")
        await fail_three_times(bot)
        await bot.warn_if_feed_broken()
        assert len(tg.sent) == 2
    run(scenario, world)
