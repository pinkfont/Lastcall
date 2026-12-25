# iPhone widget

A Home Screen widget with your next deadline, how long is left and a counter such as `1/20`. It reads
the file that Lastcall uploads to your Gist, so set that up first: [docs/GIST.md](../docs/GIST.md).

You need the Claude app on an iPhone or iPad with iOS 26.4 or later. Building widgets is a beta
feature of Claude's paid plans.

1. Run `gist.bat` and copy the **link for the phone widget**.
2. In a new Claude chat, attach `widget.js` and `widget.json` from this folder and send:

   > Make this iPhone widget for me exactly as it is in these files. Change only the DEADLINES link
   > to: (paste your link)

3. Open the chat in the Claude app on your iPhone and allow the two sites it uses
   (`gist.githubusercontent.com` and `i.ibb.co`).
4. Hold the Home Screen, tap **Edit > Add Widget**, add **Widgets** from Claude, then hold it, tap
   **Edit Widget** and choose Lastcall Deadlines.

Don't commit your own link here: anyone who has it can read your deadlines.
