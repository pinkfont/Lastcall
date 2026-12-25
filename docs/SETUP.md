# Lastcall setup guide

Lastcall reads your POLITEMall deadlines and sends them to Telegram, Google Calendar and an iPhone widget. Parts 1 and 2 give you a working tracker. Parts 3 and 4 are optional, and you can do either one without the other.

## What you need

| Part | What you get | What you need |
| --- | --- | --- |
| 1. Install | Your deadlines on the laptop | Windows laptop, Python, POLITEMall login |
| 2. Telegram | Lists, reminders and tick-off on your phone | Telegram account |
| 3. Google Calendar | A separate Lastcall calendar | Personal Google account |
| 4. iPhone widget | Next deadline on your Home Screen, with your photo | GitHub account, iPhone on iOS 26.4 or later, Claude app on a plan that includes widgets (Pro, Max or Ultra) |

Lastcall only updates while your laptop is on and the `serve.bat` window is open.

You will collect five private things: the feed link, the bot token, the Google key file, the GitHub key and the Gist link. Treat each one like a password and never post it in a chat or on GitHub.

## Part 1: Install Lastcall and connect POLITEMall

At the end of this part, double-clicking `due.bat` lists your deadlines for the next 14 days.

### Install

1. Install Python from [python.org/downloads](https://www.python.org/downloads/). On the first screen, tick the box that adds Python to PATH.
2. Open [github.com/pinkfont/lastcall](https://github.com/pinkfont/lastcall), press **Code > Download ZIP**, and extract it to a folder such as `C:\Users\you\Lastcall`. Avoid OneDrive folders.
3. Double-click `setup.bat`. It installs what Lastcall needs, runs its tests and creates your settings file. Wait for "Setup done".

### Add your POLITEMall feed

1. In POLITEMall, open **Calendar > Subscribe**, choose **All Calendars and Tasks** and copy the link.
2. In the Lastcall folder, open `config`, right-click the file `.env` and open it with Notepad.
3. Replace everything after `FEED_URL=` with your link. Leave no spaces around the `=`.
4. Save and close.

If the link ever leaks, press **Reset** in POLITEMall and paste the new one.

### Sign in for automatic ticks

1. Double-click `login.bat`. A browser window opens.
2. Sign in to POLITEMall as usual, including 2FA. The window closes by itself.

Lastcall saves the login session on your laptop, never your password. With it, submitted work is ticked off for you.

### Check it

Double-click `due.bat`. You should see your deliverables with their due dates.

## Part 2: Telegram bot

At the end of this part, your own bot answers you with your deadlines and sends reminders.

### Make the bot

1. In Telegram, open a chat with [@BotFather](https://t.me/BotFather) and send `/newbot`.
2. Send a display name, such as `My Lastcall`.
3. Send a username. It must end in `bot`, such as `yourname_lastcall_bot`, and can't be changed later.
4. BotFather replies with a token: numbers, a colon, then letters. Copy it.

### Connect it

1. Open `config\.env` in Notepad again and paste the token after `TELEGRAM_BOT_TOKEN=`. Save.
2. Double-click `serve.bat` and keep that window open.
3. In Telegram, open your new bot and send `/start` straight away. The first person to do this becomes its owner, and everyone else is refused.
4. Tap **🔄 Sync**, then send `/modules` and switch off any module you don't want to follow.
5. Optional: send `/rename` to show "Database" instead of "C207". The calendar and widget use these names too.

### Check it

Tap **📋 Due**. You should see the next 7 days. Reminders come at 8 AM: 3 days before, the day before, and on the day.

## Part 3: Google Calendar

At the end of this part, your deadlines sit in a separate calendar called Lastcall, with a ✓ on finished work. It takes about 10 minutes, on the laptop.

Lastcall writes through a *service account*, a robot Google account that can only touch the one calendar you share with it. It never sees your main calendar or your password.

### Make the calendar

In [Google Calendar](https://calendar.google.com), press **+** next to "Other calendars", then **Create new calendar**. Name it `Lastcall`.

### Make the robot account

Use a personal Google account, because schools can block step 5.

1. Open [Google Cloud](https://console.cloud.google.com) and create a project. Any name works.
2. Search for **Google Calendar API**, open it and press **Enable**.
3. Go to **IAM & Admin > Service Accounts > Create service account**. Name it `lastcall` and skip the optional steps.
4. Open the account you made and go to its **Keys** tab.
5. Press **Add key > Create new key > JSON**. A file downloads.
6. Move that file into Lastcall's `config` folder. Keep it private.

### Connect it

1. Double-click `calendar.bat`. It shows the robot's email address.
2. In Google Calendar, open the settings of your `Lastcall` calendar. Under sharing, add that email with **Make changes to events**.
3. Further down, under **Integrate calendar**, copy the **Calendar ID**. It ends with `@group.calendar.google.com`.
4. Paste it into the `calendar.bat` window and press Enter.
5. Close `serve.bat` and open it again.

### Check it

The window says "Connected" with the number of deadlines sent, and they appear in the Lastcall calendar. Tasks with no due date can't go in a calendar, so they stay in Telegram. Reminders also stay in Telegram.

## Part 4: iPhone widget and photo

At the end of this part, your Home Screen shows your next deadline, the time left and a counter such as 1/20.

The widget can't reach your laptop, so Lastcall uploads one small file to a secret GitHub Gist, and the widget reads it there. Secret means unlisted: anyone with the link can read your module names, task titles and due dates.

### Make the GitHub key

1. On GitHub, open **Settings > Developer settings > Personal access tokens > Fine-grained tokens** and press **Generate new token**.
2. Name it `lastcall-gist` and pick an expiry date. Uploads stop on that date until you make a new key.
3. Leave repository access on public repositories only.
4. Under the account permissions, set **Gists** to **Read and write**. Add nothing else.
5. Generate it and copy it. It starts with `github_pat_`.

### Start the upload

1. Double-click `gist.bat`, paste the key and press Enter.
2. It prints a **link for the phone widget**. Copy it. To see it again later, run `gist.bat` and press Enter.
3. Close `serve.bat` and open it again.

### Choose your photo (optional)

Without a photo, the widget draws a sky.

1. Upload a JPG or PNG at [imgbb.com](https://imgbb.com) with auto-delete off. The limit is 5 MB and 3000 pixels a side. Darker photos make the white text easier to read.
2. Open the photo's page. Right-click the **download button** under the photo and copy its link address, which starts with `https://i.ibb.co/`. The "Image link" on that page won't work, because it opens the page and not the picture.
3. Double-click `photo.bat` and paste the link.
4. Say where the person or thing is in the photo: left, centre or right, then top, middle or bottom. The text box then stands beside it.

Anyone with the photo's link can open the photo. To go back to the sky, run `photo.bat` and type `none`.

### Make the widget

1. Start a new Claude chat and attach `widget.js` and `widget.json` from Lastcall's [`widget`](../widget) folder.
2. Send this, with your own link at the end:

> Make this iPhone widget for me exactly as it is in these files. Change only the DEADLINES link to: (your link)

3. Open that chat in the Claude app on your iPhone. If the widget's card shows **Review** or **Allow**, tap it. It needs `gist.githubusercontent.com` and `i.ibb.co`.
4. Hold the Home Screen, tap **Edit > Add Widget**, find Claude and add **Widgets**.
5. Hold the new widget, tap **Edit Widget** and choose Lastcall Deadlines.

### Check it

Small and medium show one deadline a page: tap the arrows to move from 1/20 to 2/20. The round arrow on medium and larger sizes loads new data. By itself, the widget refreshes about every 15 to 60 minutes, whenever iOS allows it.

## Day to day

Open `serve.bat` and leave it running. It syncs when it starts and then every 2 hours, and each sync updates Telegram, the calendar and the Gist. A tick or undo in Telegram updates the calendar and the Gist straight away.

## If something goes wrong

| What you see | What to do |
| --- | --- |
| "Python was not found" | Install Python again with the PATH box ticked, then run `setup.bat` |
| "No feed configured" | Check the `FEED_URL=` line in `config\.env` |
| The bot doesn't answer | Check that the `serve.bat` window is open and the token in `config\.env` is right |
| Submitted work isn't ticked, or the widget says "Log in" | The POLITEMall login expired. Run `login.bat` |
| "No Google key found" | Move the downloaded `.json` file into the `config` folder |
| The calendar stops updating | Check that the robot's email still has **Make changes to events** |
| "GitHub says the key is wrong or has expired" | Make a new key and run `gist.bat` |
| The widget says "Sync old" | Lastcall hasn't synced for 2 days. Open `serve.bat` |
| The widget shows the sky instead of your photo | Run `photo.bat` again, then restart `serve.bat` |

## Turn a part off

- **Calendar:** delete the `GOOGLE_CALENDAR_ID` line in `config\.env`.
- **Gist and widget:** delete the `GIST_ID` and `GIST_TOKEN` lines, then delete the Gist and the key on GitHub.
- **Telegram:** clear the text after `TELEGRAM_BOT_TOKEN=`.

Restart `serve.bat` after any of these.
