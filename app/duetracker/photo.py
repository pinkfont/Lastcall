"""The phone widget's background photo (photo.bat).

The photo itself stays on ImgBB. Lastcall only checks the link, measures the picture and puts
{url, width, height, x, y} in the Gist. x and y (0 to 1) say where the subject is, so the widget
can keep its text box beside it. With no photo the widget draws a sky.
"""

from __future__ import annotations

import json
import re
import struct
from datetime import datetime

import requests

from . import gist
from .config import Settings
from .db import Store

HOST = "https://i.ibb.co/"        # the only picture site the widget is allowed to load from
MAX_BYTES = 5 * 1024 * 1024
MAX_SIDE = 3000
ACROSS = {"left": 25, "l": 25, "centre": 50, "center": 50, "c": 50, "right": 75, "r": 75}
DOWN = {"top": 25, "t": 25, "middle": 50, "m": 50, "bottom": 75, "b": 75}


class PhotoError(RuntimeError):
    """Message is safe to show the user."""


def get(store: Store, user_id: int) -> dict | None:
    return json.loads(store.get_meta(f"widget_photo:{user_id}") or "null")


def save(store: Store, user_id: int, photo: dict | None) -> None:
    store.set_meta(f"widget_photo:{user_id}", json.dumps(photo))


def check(url: str, fetch=requests.get) -> tuple[int, int]:
    """The picture's width and height, or a PhotoError that says what to do."""
    if re.match(r"https?://(www\.)?ibb\.co/", url):
        raise PhotoError("That's the ImgBB page, not the picture. On that page, right-click the download\n"
                         "button under the photo, copy its link address and paste that here.")
    if not re.fullmatch(re.escape(HOST) + r"[\w./%-]+", url):
        raise PhotoError("The widget can only load photos from ImgBB. The link must start with https://i.ibb.co/")
    try:
        with fetch(url, timeout=30, stream=True, allow_redirects=False) as resp:
            if resp.status_code != 200:
                raise PhotoError(f"ImgBB answered with error {resp.status_code}. Is the photo still there?")
            data = b""
            for chunk in resp.iter_content(65536):
                data += chunk
                if len(data) > MAX_BYTES:
                    raise PhotoError("The photo is over 5 MB. Upload a smaller version to ImgBB.")
    except requests.RequestException as exc:
        raise PhotoError(f"Couldn't reach ImgBB ({exc.__class__.__name__}).") from None
    size = measure(data)
    if not size:
        raise PhotoError("That link isn't a JPG or PNG picture.")
    if max(size) > MAX_SIDE:
        raise PhotoError(f"The photo is {size[0]} x {size[1]}. Upload a version of at most {MAX_SIDE} pixels a side,\n"
                         "because a phone widget has little memory.")
    return size


def measure(data: bytes) -> tuple[int, int] | None:
    """Width and height as shown on screen (a phone photo can be stored on its side)."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if data[:2] != b"\xff\xd8":
        return None
    at, sideways = 2, False
    while at + 9 < len(data) and data[at] == 0xFF:
        marker, length = data[at + 1], struct.unpack(">H", data[at + 2:at + 4])[0]
        if marker == 0xE1 and data[at + 4:at + 10] == b"Exif\0\0":
            sideways = _orientation(data[at + 10:at + 2 + length]) >= 5
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", data[at + 5:at + 9])
            return (height, width) if sideways else (width, height)
        at += 2 + length
    return None


def _orientation(tiff: bytes) -> int:
    order = "<" if tiff[:2] == b"II" else ">"
    try:
        start = struct.unpack(order + "I", tiff[4:8])[0]
        for i in range(struct.unpack(order + "H", tiff[start:start + 2])[0]):
            entry = start + 2 + 12 * i
            if struct.unpack(order + "H", tiff[entry:entry + 2])[0] == 0x0112:
                return struct.unpack(order + "H", tiff[entry + 8:entry + 10])[0]
    except struct.error:
        pass
    return 1


def place(typed: str, words: dict[str, int]) -> float | None:
    """'left' or '46' as a share from 0 to 1. Empty means the middle."""
    typed = typed.strip().lower().rstrip("%")
    value = words.get(typed, 50 if not typed else int(typed) if typed.isdecimal() else -1)
    return value / 100 if 0 <= value <= 100 else None


def setup(store: Store, user_id: int, settings: Settings, now: datetime, ask=input, fetch=requests.get) -> int:
    now_set = get(store, user_id)
    print("Choose the background photo of your phone widget.\n")
    print("1. Upload it at https://imgbb.com with auto-delete off.")
    print("2. On the photo's page, right-click the download button under the photo and copy its")
    print("   link address (it starts with https://i.ibb.co/).\n")
    print("Anyone who has that link can open the photo.")
    print(f"Now set: {now_set['url'] if now_set else 'no photo, the widget draws a sky'}\n")
    url = ask("Photo link (or type none for the sky): ").strip().strip("\"'\x16")
    if not url:
        print("\nNothing changed.")
        return 0
    if url.lower() == "none":
        photo = None
    else:
        try:
            width, height = check(url, fetch)
        except PhotoError as exc:
            print(f"\n{exc}")
            return 1
        print(f"\nFound it: {width} x {height}. Now say where the person or thing is in the photo,")
        print("so the text box doesn't cover it. You can also type a number from 0 to 100.\n")
        x = _ask_place(ask, "Left, centre or right? ", ACROSS)
        y = _ask_place(ask, "Top, middle or bottom? ", DOWN)
        photo = {"url": url, "width": width, "height": height, "x": x, "y": y}
    save(store, user_id, photo)
    result = gist.push_safely(store, user_id, settings, now)
    if result == "off":
        print("\nSaved, but the Gist upload isn't set up yet. Run gist.bat, then the widget can read it.")
        return 0
    if result != "ok":
        print(f"\nSaved, but the upload failed: {result}\nThe next sync tries again.")
        return 1
    print("\nDone. The widget shows it at its next refresh (15 to 60 minutes, or tap its refresh button).")
    return 0


def _ask_place(ask, question: str, words: dict[str, int]) -> float:
    while (value := place(ask(question), words)) is None:
        print("Type one of those words, or a number from 0 to 100.")
    return value
