# Lastcall

[![tests](https://github.com/pinkfont/lastcall/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/pinkfont/lastcall/actions/workflows/tests.yml)

**Never miss a POLITEMall deadline.**

A deadline tracker for Singapore polytechnic students. It pulls your deliverables
straight from **POLITEMall** (Brightspace) so you never have to check each module
page for what's due.

![The iPhone widget in two sizes, showing the next deadline, days left and a page counter](images/widget.png)

**What you get**

- **Telegram bot:** lists, reminders and marking work done, on your phone
- **Automatic ticks:** work you've submitted on POLITEMall is marked done for you
- **Google Calendar:** your deadlines in a separate calendar, with a ✓ on finished work
- **iPhone widget:** your next deadline on the Home Screen, with your own photo behind it

The calendar and the widget are optional. Everything runs on your own Windows laptop.

**[Set it up step by step →](SETUP.md)**

This is what the bot sends when you tap 📋 Due (made-up tasks):

```
📋 Due in the next 7 days (3)

Programming · Lab 5 Submission
Tue 29 Dec, 11:59 PM · in 3d 14h

Database · Quiz 2: Joins
Wed 30 Dec, 11:59 PM · in 4d 14h

Networking · Subnetting Worksheet
Thu 31 Dec, 11:59 PM · in 5d 14h

📌 2 more with no deadline set (see 📅 Due 30)
```

## Why

POLITEMall's homepage calendar doesn't show deliverables, its notifications only
carry admin news, and there's no email when work is assigned. Deadlines are spread
across every module's own calendar. This tool collects them in one place.

## How it works

```
POLITEMall calendar feed (.ics)
        │  fetcher.py   download (token never logged)
        ▼
   parser.py           filter noise, normalise, convert UTC → SGT
        ▼
     db.py             SQLite upsert, detect new / rescheduled / removed
        ▼
   reminders.py        3 days before · day before · morning of (08:00)
        ▼
  api.py (FastAPI)     REST API + background scheduler (sync every 2h)
        ▼
  telegram_bot.py      lists · ✅ tick-off · reminders
  gcal.py              copy to a separate Google Calendar (optional)
  gist.py              copy to a secret GitHub Gist → iPhone widget (optional)
  cli.py               local use

 politemall_api.py     your own login session → "has this been submitted?"
```

In the code, the Python package is named `duetracker`.

### Beyond the calendar feed

The feed only contains items that have a due date. Using your own login, Lastcall also
reads your **current** courses directly. POLITEMall keeps old modules active forever and
won't tell students which semester a course is in, so "current" means: calendar deadlines
in the last 60 days, or opened in the last 3 weeks. Each user can switch modules on or off
with `/modules` in Telegram; switched-off modules disappear from every list and alert.

- assignment folders and **quizzes** missing from the calendar
- items with **no due date but a closing date**, shown as "open until Sat 31 Jan"
- items with **no dates at all**, listed under **📌 No deadline set** (in full in Due 30)
- announcements mentioning deadlines, sent as **⚠️ Possible deadline** alerts

Reference material ("For Reference", "Sample", "Template") is skipped. The first run is
silent; after that, newly found items and announcements trigger alerts. `audit.bat`
gives a read-only report of what Lastcall would otherwise miss.

### Automatic "done" detection

The calendar feed says what's due but not whether you've handed it in. Students
can't get official Brightspace API keys, but the POLITEMall site calls the same
REST API (`/d2l/api/...`) with your logged-in session, so Lastcall does too:

- `login` opens a real browser; you sign in yourself (2FA included). Only the
  session cookies are saved locally (`.session/`, git-ignored). No password is stored.
- On each sync (the scheduler's, `/sync` in Telegram, or `due.bat`), a headless browser asks
  `/dropbox/folders/{folderId}/submissions/mysubmissions/` for each assignment and ticks
  it off if there's a submission (`done_source = 'auto'`).
- Quizzes: the attempts API is blocked for students, so Lastcall reads each course's
  **Quiz List page** (the page you see in POLITEMall, which shows "1 / Unlimited"
  attempts per quiz), falling back to a quiz's summary page ("Completed - 1").
- E-learning (SCORM packages, readings and other course content): ticked when
  POLITEMall's own completion tracking lists them under
  `/content/myItems/completions/`. Content the lecturer set to "no completion
  tracking" can't be detected and stays for you to tick.
- Folder IDs come from the feed's submission links; for links without one, the
  assignment is matched by name within its course.
- Assignments from the last 14 days are checked (matching History). If you undo an
  auto-tick, it stays undone.
- If the session expires, deadlines keep syncing from the feed and you're told to
  log in again. Requests are GET-only, few per sync, and paced.

### Cleaning the feed

A real feed for one student had **549 events across 22 modules**, but only **148
were actual deliverables**. The parser deals with:

| Problem in the raw feed | Handling |
|---|---|
| Content-release noise ("– Available", "– Availability Ends") | Keep only "Due" items |
| Titles use a hyphen *or* an en dash before the status | Regex accepts both |
| Some tasks put the status first ("Hand in - …", "Give feedback as group - …") | Prefix rule |
| Times are UTC (`15:59:59Z`) | Converted to Asia/Singapore (`11:59 PM`) |
| Type is buried in the description | Read the `Assignments:` / `Quizzes:` / `Materials:` header |
| Old semesters stay in the feed | Only upcoming items are reported |
| Feed can't tell whether you've submitted | Checked via your own POLITEMall session (see below), plus manual `done` / `undo` |
| Lecturers change or delete deadlines | Detected by event UID and reported on sync |
| The feed breaks and most deadlines vanish at once | Treated as a fault: nothing is removed, and the bot warns you |

## REST API

One backend for every client. Run it with
`python -m duetracker serve` (or `serve.bat`); interactive docs are at `/docs`.

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/health` | Liveness check (public) |
| GET | `/deliverables?days=7` | Upcoming deliverables (`all=true`, `include_done=true`) |
| POST | `/deliverables/{id}/done` · `/undo` | Mark manually |
| POST | `/sync` | Sync now (the scheduler also runs every `SYNC_INTERVAL_MINUTES`) |
| POST | `/submissions` | Laptop reports submitted assignments by feed UID |
| GET | `/history?days=14` | Completed, plus overdue items never done |
| GET | `/undated` | Items with no deadline set |
| GET · POST | `/announcements` · `/announcements/{id}/ack` | ⚠️ Possible-deadline alerts |
| GET | `/pickers/complete` · `/pickers/undo` | Choices for the bot's pickers |
| GET · PUT · DELETE | `/modules` · `/modules/{code}/alias` | List modules, rename, reset |
| PUT · GET | `/modules/{code}/follow` · `/modules/prefs` | Switch a module on/off; read choices |
| GET | `/notifications` | Pending alerts: new deadline, deadline moved, reminders |
| POST | `/notifications/{id}/ack` | Mark an alert as delivered |

All endpoints except `/health` require an `X-API-Key` header.

**Reminders** fire at 08:00 three days before, the day before, and on the day. Only
the latest applicable stage is sent (a deadline first seen on its due date gives one
message, not three), reminders stop once an item is done, and they're re-planned if a
lecturer moves the deadline. The first sync doesn't send "new deadline" alerts for
everything already in the feed.

When the API runs on the machine where you logged in, the scheduled sync checks
submissions too, and the bot warns you once if the POLITEMall login has expired
(`GET /status`).

**Hybrid deployment** ([full guide](DEPLOY.md)). The API can run on a server 24/7, but POLITEMall's sign-in
(with 2FA) needs a real screen. So submission checks run on your laptop during `sync`
and are pushed to the server's `/submissions` endpoint when `API_URL` is set.

## Telegram bot

A client of the REST API, using Telegram's Bot API directly (long polling, no extra
framework). It starts automatically with `serve` when `TELEGRAM_BOT_TOKEN` is set.

Four buttons are pinned under the chat; less-used actions are `/` commands, listed by
**☰ More** and in Telegram's `/` menu:

| Button / command | Does |
|---|---|
| 📋 Due · 📅 Due 30 | Clean list for the next 7 / 30 days (Due 30 also lists 📌 items with no deadline) |
| 🔄 Sync | Fetch from POLITEMall (and check submissions), then show the fresh list |
| ☰ More | Lists the commands below |
| `/history` | Last 14 days: ✅ done (auto / manual) · ❌ not done · ⚪ not checked automatically |
| `/complete` · `/undo` | Pick an item from a short list |
| `/rename` | Show "Database" instead of "C207" everywhere |
| `/modules` | Switch modules on/off, or add one Lastcall missed |

- Lists stay text-only; buttons appear only where you're choosing something
- Each message is handled independently, so a slow Sync never freezes the bot
- Always one message per reply: a list too long for Telegram's 4,096-character limit
  shows whole items and ends with "…and N more"
- One undeliverable alert never blocks the rest; network failures are retried later
- Alerts (8 AM 3 days before / day before / on the day, plus new, moved and
  ✅ submitted deadlines): whatever comes up at once arrives as one message grouped by
  type, with 🔗 Open-in-POLITEMall buttons only for work that's still to do
- If the feed keeps failing (3 syncs in a row, over at least 2 hours), the bot says so once,
  with what to do, then stays quiet until it recovers
- **Private:** the first chat to send `/start` becomes the owner; everyone else is
  refused. New owners are offered module renaming as part of onboarding

Create a bot with [@BotFather](https://t.me/BotFather) and put its token in `config/.env`.

## Google Calendar mirror (optional)

Lastcall can copy deadlines into a separate Google Calendar on every sync, with `✓` on
finished work, so phone widgets and calendar apps can show them. Setup:
[GOOGLE_CALENDAR.md](GOOGLE_CALENDAR.md).

## GitHub Gist upload (optional)

Lastcall can also upload deadlines to one secret (unlisted) Gist after every sync, so a phone
widget can load them from a web link. Anyone with the link can read it. Setup:
[GIST.md](GIST.md). `photo.bat` sets the widget's background photo; the widget itself is in
[widget/](../widget).

## Project layout

```
setup.bat  login.bat  due.bat  serve.bat  autosync.bat  audit.bat  calendar.bat  gist.bat  photo.bat   double-click commands (Windows)
app/       duetracker/ (code) · tests/ · requirements*.txt · tools/ · .venv/
config/    .env (your settings, git-ignored) · .env.example
data/      database, saved POLITEMall login, logs (git-ignored)
deploy/    Dockerfile · compose.yaml (app + Caddy HTTPS) · install.sh · update.sh
widget/    the iPhone Home Screen widget
docs/      this README · SETUP.md · DEPLOY.md · GOOGLE_CALENDAR.md · GIST.md
```

## Setup

On Windows, follow the [step-by-step guide](SETUP.md). For other systems or development:

```bash
pip install -r app/requirements.txt
cp config/.env.example config/.env     # then paste your feed link as FEED_URL
```

Get the feed link from **POLITEMall → Calendar → Subscribe → "All Calendars and Tasks"**.

> The link contains a private token. Anyone with it can read your calendar.
> Keep it in `config/.env` (git-ignored), and press **Reset** in POLITEMall if it ever leaks.

## Usage

On Windows you can just double-click `setup.bat` once, `login.bat` once, then `due.bat`.
`serve.bat` runs the API locally.

Run the Python commands from inside `app/`:

```bash
cd app
python -m duetracker login             # one-time sign-in for automatic "done" detection
python -m duetracker sync              # fetch the feed, show what's new or changed
python -m duetracker due               # next 7 days
python -m duetracker due --days 30
python -m duetracker due --all
python -m duetracker done 114          # mark as submitted
python -m duetracker undo 114
python -m duetracker serve             # REST API + scheduler
python -m duetracker calendar          # set up the Google Calendar mirror
python -m duetracker gist              # set up the Gist upload for the widget
python -m duetracker photo             # choose the widget's background photo
python -m duetracker audit             # read-only: what POLITEMall has that Lastcall doesn't track
```

What `due` prints:

```
$ python -m duetracker due
3 due in the next 7 days:

[ ] #114  C207    Week 6 - Deliverables Submissions
           Assignment · Sun 29 Nov, 11:59 PM (in 3d 12h)
[ ] #115  C207    Week 6 Deliverables
           Assignment · Sun 29 Nov, 11:59 PM (in 3d 12h)
[ ] #116  C210    Week 06 Deliverables
           Assignment · Sun 29 Nov, 11:59 PM (in 3d 12h)
```

## Tests

```bash
cd app
python -m pytest
```

Tests use `tests/sample_feed.ics`, a made-up feed that reproduces each messy case
above. No real student data is committed. GitHub Actions runs them on every push to
`main` and every pull request, on Python 3.12 and 3.14.

## Roadmap

- [x] Feed parsing and cleaning
- [x] SQLite storage with change detection
- [x] CLI
- [x] Automatic "done" detection for assignments
- [x] Quizzes: detected and auto-ticked
- [x] Items outside the calendar: open-until dates, 📌 no-deadline items, ⚠️ announcement alerts
- [x] REST API (FastAPI) with API-key auth
- [x] Scheduled sync + reminder planning (3 days, 1 day, morning of)
- [x] Telegram bot: menu, clean lists, history, pickers, module renaming, alerts
- [x] Deployment: Docker + Caddy (auto HTTPS) on a Linux server; the laptop pushes
      submission checks every 2 hours via a background task
- [x] Google Calendar mirror with finished work marked
- [x] GitHub Gist upload for the phone widget, with an own background photo
- [ ] Multi-user onboarding (paste your own feed link)
