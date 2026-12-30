# Reel Researcher

Share an Instagram reel, an Instagram post with pictures or a YouTube video from your phone. Your PC goes through it,
researches what is in it, checks the findings and files a compact summary in a folder and a local database.

## Install

1. Install [Tailscale](https://tailscale.com/download) on the PC and on the phone and sign in with the same account.
2. Double-click `setup.cmd`. It installs everything into this folder and ends with a list of anything still to do.
3. Open the **Phone** page at http://127.0.0.1:8765/ and scan the code with the phone.

The program starts with Windows. Claude Code must be installed and signed in, because it does the thinking on your normal
Claude plan.

## Use

- **Phone:** tap Share, choose Reel Researcher. If the PC is off, the phone keeps the link and sends it later.
- **PC:** http://127.0.0.1:8765/ shows everything. `Research\` holds the same as folders.
- **If Instagram refuses a reel:** save the video in Instagram and share the saved file.
- **If downloads stop working:** run `update.cmd`. Instagram and YouTube change often.

- **Usage** on the page shows how full your Claude limits are and what each video used.

## Good to know

- A reel is listened to first. If its words are enough, its pictures are never looked at. Otherwise the text on screen is read too,
  and only the few pictures that are needed to understand the main point are kept, each in its finished state.
- Of a post with pictures, every slide is fetched (20 at most), the text on it is read and Claude sees them all. Only the few
  slides that are needed are kept. Videos inside such a post are not watched.
- A video that goes to Skipped keeps only its basic ideas and the reason: no pictures and no research. What was said in it
  (of a post, the text on its slides) and its caption stay in the database and can be read later at
  `http://127.0.0.1:8765/api/items/ID` (ID is the number at the end of its page address). The search does not look through them.
- What was said in a video is kept until you set `keep_words_days` in `config.json`, for example to 1. After that many days it is
  deleted, also from the search. The summary and pictures stay, and a video that still waits to be read keeps its words until then.
  This happens while the program runs, or at its next start. Restart the program after changing the setting.
- A site whose connection is cut off, as virus scanners do with dangerous pages, is never opened again and shown as a warning.
  To allow it again: `.venv\Scripts\python -m reelr allow example.com`.
- Reels are deleted after everything is extracted. YouTube videos are never downloaded; only captions, preview pictures and
  single frames are fetched. Without captions, the sound is streamed and transcribed in memory.
- No Instagram or YouTube account is used.
- `about-me.md` is optional: describe what you work on and the verdicts will fit you better.
- `config.json` holds the settings, for example which Claude models are used. `reelr.log` holds errors.
- Uninstall: delete "Reel Researcher" from the Startup folder (`shell:startup`), run
  `tailscale serve --tcp=8766 off`, then delete this folder. Your results are in `Research\`.
