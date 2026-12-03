"""Read your own submissions from POLITEMall (Brightspace) using your own login.

Students can't get official Brightspace API keys, but the POLITEMall website calls
the same API (/d2l/api/...) with your logged-in session. We do the same:

  1. `login` opens a real browser window; you sign in yourself (2FA included).
     The session cookies are saved to SESSION_DIR. Your password is never stored.
  2. During `sync`, a headless browser reuses that session to ask the API whether
     you've submitted to each upcoming assignment.

Only GET requests are made, a few per sync, and only for your own data.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

LOGIN_TIMEOUT_MS = 5 * 60 * 1000  # time you have to finish signing in
REQUEST_PAUSE_SECONDS = 0.4       # be gentle with the school's server
BROWSER_CHANNELS = ("msedge", "chrome", None)  # use an installed browser if possible


class SessionExpired(RuntimeError):
    pass


class NotLoggedIn(RuntimeError):
    pass


def base_url_from(feed_url: str) -> str:
    parts = urlsplit(feed_url)
    return f"{parts.scheme}://{parts.netloc}"


def ids_from_link(link: str | None) -> tuple[int | None, int | None]:
    """Return (course id `ou`, assignment folder id `db`) found in a POLITEMall link."""
    if not link:
        return None, None
    ou = re.search(r"[?&]ou=(\d+)", link)
    db = re.search(r"[?&]db=(\d+)", link)
    return (int(ou.group(1)) if ou else None, int(db.group(1)) if db else None)


def quiz_id_from_link(link: str | None) -> int | None:
    match = re.search(r"[?&]qi=(\d+)", link or "")
    return int(match.group(1)) if match else None


def html_to_text(page: str) -> str:
    """Visible text of an HTML page: drop scripts/styles/tags, collapse whitespace."""
    import html as htmllib
    page = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", page)
    page = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d|td|th)>", "\n", page)
    page = re.sub(r"<[^>]+>", " ", page)
    page = htmllib.unescape(page)
    lines = [re.sub(r"[ \t\xa0]+", " ", line).strip() for line in page.splitlines()]
    return "\n".join(line for line in lines if line)


ATTEMPTS_RE = re.compile(r"^(\d+)\s*/\s*(\d+|Unlimited)$", re.IGNORECASE)
COMPLETED_RE = re.compile(r"Completed\s*-\s*(\d+)", re.IGNORECASE)


def parse_quiz_attempts(page_text: str, quiz_names: list[str]) -> dict[str, int]:
    """Read attempt counts from a course's Quiz List page ("DevOps Essentials ... 1 / Unlimited").

    The API won't show students their own attempts, but this page (the one you see in
    POLITEMall) lists them: each quiz name is followed a line or two later by "N / limit"."""
    lines = [line.strip() for line in page_text.splitlines()]
    wanted = {_normalise(n): n for n in quiz_names}
    counts: dict[str, int] = {}
    for i, line in enumerate(lines):
        key = _normalise(line)
        if key not in wanted or key in counts:
            continue
        for nxt in lines[i + 1:i + 5]:
            if _normalise(nxt) in wanted:   # reached the next quiz without finding a count
                break
            if m := ATTEMPTS_RE.match(nxt):
                counts[key] = int(m.group(1))
                break
    return counts


def _normalise(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", name.lower())


def _launch(playwright, **kwargs):
    last_error = None
    for channel in BROWSER_CHANNELS:
        try:
            if channel:
                return playwright.chromium.launch(channel=channel, **kwargs)
            return playwright.chromium.launch(**kwargs)
        except Exception as exc:  # browser not installed: try the next one
            last_error = exc
    raise RuntimeError(
        "Couldn't start a browser. Install Microsoft Edge or Chrome, or run "
        "`python -m playwright install chromium`."
    ) from last_error


from .paths import DATA_DIR  # noqa: E402

LOGIN_LOG = DATA_DIR / "login_debug.txt"

FETCH_JS = """async (url) => {
    try {
        const r = await fetch(url, {credentials: "include", redirect: "manual"});
        return {status: r.status, type: r.headers.get("content-type") || "", text: await r.text()};
    } catch (e) {
        return {status: -1, type: "", text: String(e)};
    }
}"""


def _page_get(page, path: str) -> dict:
    """GET an API path from inside the page, exactly like POLITEMall's own scripts do."""
    return page.evaluate(FETCH_JS, path)


def _whoami_ok(page) -> tuple[bool, str]:
    versions = _page_get(page, "/d2l/api/versions/")
    if versions["status"] != 200 or "json" not in versions["type"]:
        return False, f"versions -> {versions['status']} {versions['type'][:30]}"
    lp = next((v["LatestVersion"] for v in json.loads(versions["text"]) if v.get("ProductCode") == "lp"), None)
    who = _page_get(page, f"/d2l/api/lp/{lp}/users/whoami")
    ok = who["status"] == 200 and "json" in who["type"]
    return ok, f"whoami(lp {lp}) -> {who['status']} {who['type'][:30]}"


def login(base_url: str, session_dir: str | Path) -> None:
    """Open a visible browser, let the user sign in, then save the session."""
    from playwright.sync_api import sync_playwright

    session_dir = Path(session_dir)
    session_dir.mkdir(parents=True, exist_ok=True)
    host = urlsplit(base_url).netloc
    LOGIN_LOG.parent.mkdir(parents=True, exist_ok=True)
    log = open(LOGIN_LOG, "w", encoding="utf-8")
    with sync_playwright() as p:
        browser = _launch(p, headless=False)
        context = browser.new_context()
        page = context.new_page()
        page.goto(f"{base_url}/d2l/home")
        print("A browser window has opened. Sign in to POLITEMall there.")
        print("It will close by itself once you're signed in.")
        deadline = time.monotonic() + LOGIN_TIMEOUT_MS / 1000
        try:
            while time.monotonic() < deadline:
                page.wait_for_timeout(2000)
                # Use whichever tab is currently on POLITEMall (sign-in may open new ones).
                pm_pages = [pg for pg in context.pages if urlsplit(pg.url).netloc == host]
                if not pm_pages:
                    log.write(f"waiting: no tab on {host} yet\n")
                    continue
                pg = pm_pages[-1]
                try:
                    ok, detail = _whoami_ok(pg)
                except Exception as exc:  # page navigating mid-check
                    ok, detail = False, f"check error: {exc.__class__.__name__}"
                log.write(f"{urlsplit(pg.url).path}: {detail}\n")
                log.flush()
                if ok:
                    context.storage_state(path=str(session_dir / "state.json"))
                    print("Signed in detected.")
                    return
            raise TimeoutError(f"Didn't detect a sign-in within 5 minutes. Details in data/{LOGIN_LOG.name}.")
        finally:
            log.close()
            browser.close()


class SubmissionClient:
    """Headless client that reuses the saved session. Use as a context manager."""

    def __init__(self, base_url: str, session_dir: str | Path):
        self.base_url = base_url
        self.state_file = Path(session_dir) / "state.json"
        self._folders_cache: dict[int, list[dict]] = {}
        self._quiz_cache: dict[int, list[dict]] = {}
        self._content_cache: dict[int, set[str] | None] = {}
        self._attempt_cache: dict[int, dict[str, int] | None] = {}
        self._le_version: str | None = None

    def __enter__(self) -> "SubmissionClient":
        if not self.state_file.exists():
            raise NotLoggedIn("Not logged in yet. Run login.bat (python -m duetracker login).")
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        self._browser = _launch(self._pw, headless=True)
        self._context = self._browser.new_context(storage_state=str(self.state_file))
        self._page = self._context.new_page()
        try:
            # A light same-origin page, so API calls run in POLITEMall's own origin.
            self._page.goto(f"{self.base_url}/d2l/api/versions/")
            self._check_session()
        except Exception:
            self._browser.close()
            self._pw.stop()
            raise
        return self

    def __exit__(self, *exc) -> None:
        try:
            # Save refreshed cookies so the session lasts as long as possible.
            self._context.storage_state(path=str(self.state_file))
        except Exception:
            pass
        self._browser.close()
        self._pw.stop()

    # ---- API helpers -------------------------------------------------------

    def _get(self, path: str):
        time.sleep(REQUEST_PAUSE_SECONDS)
        resp = _page_get(self._page, path)
        status, content_type = resp["status"], resp["type"]
        if status in (0, 301, 302, 401) or "text/html" in content_type:
            # 0 = opaque redirect (to the login page)
            raise SessionExpired("POLITEMall session expired. Run login.bat again.")
        if status in (403, 404):
            return None  # not visible to you / doesn't exist
        if not 200 <= status < 300:
            raise RuntimeError(f"POLITEMall API returned HTTP {status} for {path}")
        return json.loads(resp["text"])

    def _check_session(self) -> None:
        versions = self._get("/d2l/api/versions/") or []
        latest = {v.get("ProductCode"): v.get("LatestVersion") for v in versions}
        if not latest.get("le") or not latest.get("lp"):
            raise RuntimeError("POLITEMall did not report its API versions.")
        self._le_version = latest["le"]
        self._lp_version = latest["lp"]
        # The versions list is public; whoami only works with a valid session.
        if self._get(f"/d2l/api/lp/{latest['lp']}/users/whoami") is None:
            raise SessionExpired("POLITEMall session expired. Run login.bat again.")

    def _folders(self, ou: int) -> list[dict]:
        if ou not in self._folders_cache:
            self._folders_cache[ou] = self._get(f"/d2l/api/le/{self._le_version}/{ou}/dropbox/folders/") or []
        return self._folders_cache[ou]

    # ---- public ------------------------------------------------------------

    @property
    def le(self) -> str:
        return self._le_version

    @property
    def lp(self) -> str:
        return self._lp_version

    def get(self, path: str):
        """Read-only GET of any POLITEMall API path with your session (None if not visible)."""
        return self._get(path)

    def page_text(self, path: str) -> tuple[int, str]:
        """Read-only: open a normal POLITEMall page (as in your browser) and return its visible text."""
        time.sleep(REQUEST_PAUSE_SECONDS)
        resp = _page_get(self._page, path)
        return resp["status"], html_to_text(resp["text"])

    def find_folder_id(self, ou: int, title: str) -> int | None:
        """For links without a folder id: match the assignment by name within the course."""
        wanted = _normalise(title)
        for folder in self._folders(ou):
            if _normalise(folder.get("Name", "")) == wanted:
                return folder.get("Id")
        return None

    def quizzes(self, ou: int) -> list[dict]:
        """All quizzes in a course (the API pages them)."""
        if ou not in self._quiz_cache:
            out, path = [], f"/d2l/api/le/{self._le_version}/{ou}/quizzes/"
            while path:
                page = self._get(path) or {}
                out += page.get("Objects", [])
                nxt = page.get("Next")
                if nxt:
                    parts = urlsplit(nxt)
                    path = parts.path + (f"?{parts.query}" if parts.query else "")
                else:
                    path = None
            self._quiz_cache[ou] = out
        return self._quiz_cache[ou]

    def _list_pages(self, path: str) -> list[dict] | None:
        """Follow an ObjectListPage ({Objects, Next}). None if POLITEMall won't show it."""
        out = []
        while path:
            try:
                page = self._get(path)
            except SessionExpired:  # blocked routes come back as a login page
                return None
            if page is None:
                return None
            out += page.get("Objects", []) if isinstance(page, dict) else []
            nxt = page.get("Next") if isinstance(page, dict) else None
            if nxt:
                parts = urlsplit(nxt)
                path = parts.path + (f"?{parts.query}" if parts.query else "")
            else:
                path = None
        return out

    def content_items(self, ou: int, completed: bool) -> list[dict] | None:
        """Your scheduled course content (e-learning, SCORM packages, readings...).
        completed=True: only what POLITEMall counts as done by you."""
        route = "myItems/completions/" if completed else "myItems/"
        return self._list_pages(f"/d2l/api/le/{self._le_version}/content/{route}?orgUnitIdsCSV={ou}")

    def has_completed_content(self, ou: int, title: str) -> bool | None:
        """True if POLITEMall marks this content item as completed by you,
        False if not, None if it won't say."""
        if ou not in self._content_cache:
            done = self.content_items(ou, completed=True)
            self._content_cache[ou] = (None if done is None else
                                       {_normalise(i.get("ItemName", "")) for i in done if i.get("DateCompleted")})
        names = self._content_cache[ou]
        if names is None:
            return None
        return _normalise(title) in names

    def folders(self, ou: int) -> list[dict]:
        return self._folders(ou)

    def find_quiz_id(self, ou: int, title: str) -> int | None:
        wanted = _normalise(title)
        for quiz in self.quizzes(ou):
            if _normalise(quiz.get("Name", "")) == wanted:
                return quiz.get("QuizId")
        return None

    def _attempts_from_quiz_list(self, ou: int) -> dict[str, int] | None:
        if ou not in self._attempt_cache:
            status, text = self.page_text(f"/d2l/lms/quizzing/user/quizzes_list.d2l?ou={ou}")
            names = [q.get("Name", "") for q in self.quizzes(ou)]
            self._attempt_cache[ou] = parse_quiz_attempts(text, names) if status == 200 else None
        return self._attempt_cache[ou]

    def has_completed_quiz(self, ou: int, quiz_id: int) -> bool | None:
        """True if you've done the quiz, False if not, None if POLITEMall won't say.

        1. The quiz-attempts API (blocked for students at RP, but may work elsewhere)
        2. The course's Quiz List page: attempt counts for every quiz on one page
        3. The quiz's own summary page: "Attempts: ... Completed - 1"
        """
        try:
            data = self._get(f"/d2l/api/le/{self._le_version}/{ou}/quizzes/{quiz_id}/attempts/")
        except SessionExpired:  # POLITEMall answers blocked API calls with a login page
            data = None
        if data:
            attempts = data.get("Objects", []) if isinstance(data, dict) else data
            return any(a.get("Completed", True) is not False for a in attempts if isinstance(a, dict))

        name = next((q.get("Name", "") for q in self.quizzes(ou) if q.get("QuizId") == quiz_id), None)
        counts = self._attempts_from_quiz_list(ou)
        if name and counts is not None and _normalise(name) in counts:
            return counts[_normalise(name)] > 0

        status, text = self.page_text(f"/d2l/lms/quizzing/user/quiz_summary.d2l?qi={quiz_id}&ou={ou}")
        if status == 200 and (m := COMPLETED_RE.search(text)):
            return int(m.group(1)) > 0
        return None

    def has_submitted(self, ou: int, db: int) -> bool | None:
        """True/False if known, None if POLITEMall won't say (e.g. no access)."""
        data = self._get(f"/d2l/api/le/{self._le_version}/{ou}/dropbox/folders/{db}/submissions/mysubmissions/")
        if data is None:
            return None
        entries = data if isinstance(data, list) else [data]
        return any(entry.get("Submissions") for entry in entries if isinstance(entry, dict))
