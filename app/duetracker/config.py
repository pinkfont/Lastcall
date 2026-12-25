"""Settings come from environment variables (or a local .env file, never committed)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from .paths import CONFIG_DIR, DATA_DIR, data_path


@dataclass(frozen=True)
class Settings:
    feed_source: str  # FEED_URL, or FEED_FILE for offline development
    db_path: str
    user_name: str
    timezone: str
    politemall_url: str  # e.g. https://rplms.polite.edu.sg (used for login + submissions)
    session_dir: str
    api_key: str = ""                # protects the REST API
    api_url: str = ""                # where the laptop pushes auto-done results (deployed API)
    sync_interval_minutes: int = 120
    host: str = "127.0.0.1"
    port: int = 8000
    submission_check: str = "local"  # local: this machine checks POLITEMall; remote: a laptop pushes results
    telegram_bot_token: str = ""
    notify_interval_seconds: int = 60
    google_calendar_id: str = ""     # the separate calendar deadlines are mirrored to (optional)
    gist_token: str = ""             # GitHub key that can only edit Gists (optional)
    gist_id: str = ""                # the secret Gist deadlines are uploaded to
    google_key_file: str = ""        # default: the service-account .json found in config/


def load_settings() -> Settings:
    # config/.env first, then a .env in the current folder. Real environment
    # variables (as set on a hosting platform) always win over both.
    load_dotenv(CONFIG_DIR / ".env")
    load_dotenv(Path.cwd() / ".env")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    feed = os.getenv("FEED_URL") or os.getenv("FEED_FILE")
    if not feed:
        raise SystemExit(
            "No feed configured. Copy config/.env.example to config/.env and set FEED_URL "
            "(POLITEMall > Calendar > Subscribe > All Calendars and Tasks)."
        )
    return Settings(
        feed_source=feed.strip(),
        db_path=str(data_path(os.getenv("DB_PATH", "duetracker.db"))),
        user_name=os.getenv("USER_NAME", "me"),
        timezone=os.getenv("TIMEZONE", "Asia/Singapore"),
        politemall_url=os.getenv("POLITEMALL_URL") or _base_url(feed.strip()),
        session_dir=str(data_path(os.getenv("SESSION_DIR", ".session"))),
        api_key=os.getenv("API_KEY", "").strip(),
        api_url=os.getenv("API_URL", "").strip().rstrip("/"),
        sync_interval_minutes=int(os.getenv("SYNC_INTERVAL_MINUTES", "120")),
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "8000")),
        submission_check=os.getenv("SUBMISSION_CHECK", "local").strip().lower(),
        telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        notify_interval_seconds=int(os.getenv("NOTIFY_INTERVAL_SECONDS", "60")),
        google_calendar_id=os.getenv("GOOGLE_CALENDAR_ID", "").strip(),
        google_key_file=os.getenv("GOOGLE_KEY_FILE", "").strip(),
        gist_token=os.getenv("GIST_TOKEN", "").strip(),
        gist_id=os.getenv("GIST_ID", "").strip(),
    )


def save_setting(name: str, value: str, comment: str = "", env_file: Path = CONFIG_DIR / ".env") -> None:
    """Set one line in config/.env and leave the rest as it is."""
    text = env_file.read_text(encoding="utf-8") if env_file.exists() else ""
    line = f"{name}={value}"
    if re.search(rf"^{name}=.*$", text, re.M):
        text = re.sub(rf"^{name}=.*$", lambda _: line, text, flags=re.M)
    else:
        text = text.rstrip("\n") + (f"\n\n# {comment}\n" if comment else "\n") + line + "\n"
    env_file.write_text(text, encoding="utf-8")


def _base_url(feed: str) -> str:
    if feed.startswith(("http://", "https://")):
        from urllib.parse import urlsplit
        parts = urlsplit(feed)
        return f"{parts.scheme}://{parts.netloc}"
    return "https://rplms.polite.edu.sg"

