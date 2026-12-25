# GitHub Gist upload

After each sync, and right after a tick or undo in Telegram, Lastcall replaces one small file
in a secret GitHub Gist. The phone widget loads that file from its web link.

**Who can read it:** anyone who has the link. "Secret" means unlisted, not locked. Older
versions stay visible in the Gist's history, and your GitHub username shows on its page.

**What's in it:** module names, task titles, due dates, done or not, the last sync time, and the link of the
widget's background photo if you set one.
Not in it: your name, POLITEMall links, or any login. This never touches the Lastcall repo.

## Setup (once, about 3 minutes)

1. On GitHub: **Settings > Developer settings > Personal access tokens > Fine-grained tokens >
   Generate new token**.
2. Name it `lastcall-gist` and pick an expiry date. When it expires, uploads stop until you
   make a new key and run `gist.bat` again.
3. Leave repository access on **Public repositories** (read-only). Add no repository permission.
4. Under the account (user) permissions, set **Gists** to **Read and write**. Add nothing else.
5. Generate it and copy it. It starts with `github_pat_`.
6. Double-click `gist.bat` and paste it. Lastcall makes the Gist and saves both values in
   `config/.env`, which git ignores.
7. Copy the **link for the phone widget** that it prints. Run `gist.bat` again and press Enter to
   see it again.
8. Restart `serve.bat`.

> The key works like a password. Don't send it to anyone.

## Background photo (optional)

With no photo, the widget draws a sky. To use your own:

1. Upload a JPG or PNG at [imgbb.com](https://imgbb.com), with auto-delete off. At most 5 MB and
   3000 pixels a side.
2. On the photo's page, right-click the download button under the photo and copy its link address.
   It starts with `https://i.ibb.co/`. (The "Image link" shown there opens the page, not the picture.)
3. Double-click `photo.bat`, paste the link, and say where the person or thing is in the photo, so
   the widget's text box stands beside it.

Type `none` in `photo.bat` to go back to the sky. Anyone who has the link can open the photo. The
widget loads photos from ImgBB only, because the sites it may use are fixed in its code.

## Phone widget

The widget's code is in [`widget/`](../widget). It runs in the Claude app on an iPhone or iPad
(iOS 26.4 or later). Steps: [widget/README.md](../widget/README.md).

To stop the upload: delete the `GIST_ID` and `GIST_TOKEN` lines in `config/.env`, then delete the Gist
and the key on GitHub.
