"""The widget's background photo, tested with made-up pictures and a fake ImgBB."""

import json
import struct
from types import SimpleNamespace

import pytest

from duetracker import gist, photo
from tests.test_gist import KEY, NOW, FakeGitHub, env, item  # noqa: F401  (env is a fixture)

LINK = "https://i.ibb.co/abc123/me.jpg"


def png(width, height):
    return b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + struct.pack(">II", width, height)


def jpeg(width, height, turn=None):
    exif = b""
    if turn:
        tiff = b"II*\0" + struct.pack("<IH", 8, 1) + struct.pack("<HHIHH", 0x0112, 3, 1, turn, 0)
        exif = b"\xff\xe1" + struct.pack(">H", len(tiff) + 8) + b"Exif\0\0" + tiff
    return b"\xff\xd8" + exif + b"\xff\xc0" + struct.pack(">HBHH", 11, 8, height, width) + b"\0" * 8


def site(data, status=200):
    class Reply:
        status_code = status
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def iter_content(self, size): yield data
    return lambda url, **_: Reply()


def test_measures_png_and_jpeg_and_turned_phone_photos():
    assert photo.measure(png(1618, 1080)) == (1618, 1080)
    assert photo.measure(jpeg(1618, 1080)) == (1618, 1080)
    assert photo.measure(jpeg(1618, 1080, turn=1)) == (1618, 1080)
    assert photo.measure(jpeg(1618, 1080, turn=6)) == (1080, 1618)
    assert photo.measure(b"<html>") is None and photo.measure(b"\xff\xd8\xff") is None


@pytest.mark.parametrize("url, reply, word", [
    ("https://ibb.co/DPvj", site(b""), "download"),
    ("https://example.com/a.jpg", site(b""), "ImgBB"),
    ("http://i.ibb.co/a/b.jpg", site(b""), "ImgBB"),
    (LINK, site(b"", 404), "404"),
    (LINK, site(b"<html>"), "JPG or PNG"),
    (LINK, site(png(4032, 3024)), "3000"),
    (LINK, site(b"x" * (photo.MAX_BYTES + 1)), "5 MB"),
])
def test_bad_links_say_what_to_do(url, reply, word):
    with pytest.raises(photo.PhotoError, match=word):
        photo.check(url, reply)


def test_place():
    assert [photo.place(t, photo.ACROSS) for t in ("Left", " centre ", "r", "46", "46%", "")] == [.25, .5, .75, .46, .46, .5]
    assert photo.place("101", photo.ACROSS) is None and photo.place("up", photo.ACROSS) is None


def test_setup_puts_the_photo_in_the_gist_and_takes_it_out(env, monkeypatch):  # noqa: F811
    store, uid, github, client = env
    monkeypatch.setattr(gist, "GistClient", lambda token: client)
    on = SimpleNamespace(gist_token=KEY, gist_id="g1")

    def run(*typed, settings=on):
        answers = iter(typed)
        return photo.setup(store, uid, settings, NOW, ask=lambda _: next(answers), fetch=site(jpeg(1618, 1080)))

    assert run(LINK, "sideways", "46", "") == 0  # asks again after a wrong word
    assert github.data()["photo"] == {"url": LINK, "width": 1618, "height": 1080, "x": .46, "y": .5}
    assert run("") == 0 and photo.get(store, uid)["url"] == LINK  # Enter changes nothing
    assert run("https://example.com/x.jpg") == 1 and photo.get(store, uid)["url"] == LINK
    assert run("none") == 0 and github.data()["photo"] is None
    assert run(LINK, "", "", settings=SimpleNamespace(gist_token="", gist_id="")) == 0
    gist.push(store, uid, client, "g1", NOW, check="ok")  # a later sync brings it along
    assert json.loads(github.files["g1"])["photo"]["url"] == LINK


def test_raw_link_always_gives_the_newest_version():
    raw = "https://gist.githubusercontent.com/me/7f66/raw/0123456789abcdef/lastcall.json"
    assert gist.raw_link({"files": {"lastcall.json": {"raw_url": raw}}}) == \
        "https://gist.githubusercontent.com/me/7f66/raw/lastcall.json"
    assert gist.raw_link({"id": "g1"}) == ""
