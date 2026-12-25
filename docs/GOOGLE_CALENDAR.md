# Google Calendar mirror

Lastcall can copy your deadlines into a separate Google Calendar, so your phone (or a
widget) shows them too. It goes one way: Lastcall writes, Google Calendar shows.

- Updated on every sync, and right after you tick or undo something in Telegram
- Finished work gets a `✓ ` in front of its title; items removed by the lecturer disappear
- Items with no date at all (📌) can't go in a calendar, so they stay in Telegram only
- Google sends no reminders for these; Telegram still does that
- Module names, titles and links are stored in your Google account

## Setup (once, about 10 minutes, on your computer)

Lastcall uses a *service account*: a robot Google account that can only touch the one
calendar you share with it. It never sees your main calendar or your password.

**1. Make the calendar.** In [Google Calendar](https://calendar.google.com), next to
"Other calendars", choose **+ > Create new calendar**. Name it `Lastcall`.

**2. Make the robot.** In [Google Cloud](https://console.cloud.google.com):

1. Create a project (any name, e.g. `lastcall`).
2. Search for **Google Calendar API**, open it and press **Enable**.
3. Go to **IAM & Admin > Service Accounts > Create service account**. Name it `lastcall`
   and skip the optional steps (it needs no roles).
4. Open it, then **Keys > Add key > Create new key > JSON**. A file downloads.
5. Move that file into Lastcall's `config` folder. Any file name is fine.

> The key file works like a password. `config/*.json` is git-ignored, so it won't be
> committed. Don't send it to anyone. If it leaks, delete the key on the same page.

**3. Connect them.** Run `setup.bat` once (it installs Google's library), then
`calendar.bat`. It shows the robot's email and asks for the Calendar ID:

1. Calendar settings of `Lastcall` > sharing > add the robot's email with
   **Make changes to events**.
2. Same page, **Integrate calendar** > copy the **Calendar ID**
   (it ends with `@group.calendar.google.com`) and paste it into the window.

Restart `serve.bat` afterwards.

To stop: delete the `GOOGLE_CALENDAR_ID` line in `config/.env`.
