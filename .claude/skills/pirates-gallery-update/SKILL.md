---
name: pirates-gallery-update
description: Check the Pirates U16 Google Drive folder for newly uploaded photos and add them to the password-protected gallery at blackstarmedia.com.au/pirates/, which means sorting them into game folders, parking blurry shots, and tagging players by face. Use when new game photos have been uploaded, when asked to update, refresh or process the Pirates gallery, or when the scheduled new-uploads check fires.
---

# Pirates gallery: process new uploads

The gallery page (`pirates/index.html`) is static. It reads everything live from Drive through the Apps Script web app (`scripts/pirates-gallery.gs`), so **a run never changes the repo.** It changes three things in Drive:
- the game folders
- the blurry-review folder
- the private player-tags JSON

Everything goes through the web app's automation actions (`pending`, `organise`, `addTags`, `markProcessed`). These need the gallery password **and** the tagging password.

All the work is done by `scripts/gallery.py`, one subcommand per step. Each step reads and writes files in `$WORK`.

## Privacy rules (non-negotiable)

These are children's photos, used with every parent's consent.
- Never commit photos, face crops, embeddings, player names or passwords to the repo, which is public.
- Never put any of those in a PR, comment or commit message.
- Keep `$WORK` in the scratchpad or `/tmp`, never inside the repo.
- Always finish with `gallery.py clean`, even when a step fails.
- Never share a photo outside the gallery.

## Run

```bash
export WORK=<scratchpad>/pirates-run PIRATES_PASSWORD=... PIRATES_TAG_PASSWORD=...
S=.claude/skills/pirates-gallery-update/scripts
python3 $S/gallery.py pending      # exit 3: nothing new -> stop quietly. exit 4: upload still running -> stop quietly
bash    $S/setup.sh                # packages + models (about 1 min; skipped if already present)
python3 $S/gallery.py exif         # only needed when pending listed loose photos
python3 $S/gallery.py plan         # shows the proposed games; sanity-check them (below)
python3 $S/gallery.py organise
python3 $S/gallery.py download
python3 $S/gallery.py faces
python3 $S/gallery.py refs
python3 $S/gallery.py blur
python3 $S/gallery.py match
python3 $S/gallery.py review
python3 $S/gallery.py apply
python3 $S/gallery.py covers       # cover for each folder that has none yet (see "Covers")
#   look at $WORK/covers/sheet.jpg and covers/alts.jpg; fix with covers_pick / covers_try
python3 $S/gallery.py covers --apply
python3 $S/gallery.py verify
python3 $S/gallery.py clean        # ALWAYS
```

About 5 to 15 minutes per 500 photos on 4 cores.

### What each step decides

**pending: what counts as new**
- Every photo sitting loose in the gallery root (`18V0NO9Me4r8NFBcfgkihZS91B6iofCcu`) is new.
- So is any photo added to a game folder after the watermark (Script property `LAST_PROCESSED`, set by `apply`).
- The first ever run sets the watermark to "now".
- If the newest upload is under 20 minutes old, the uploader is probably still going, so stop and let the next run pick it up.

**plan and organise: sorting loose photos into games**
- Loose photos are grouped by capture time (EXIF).
  - A gap of 25 minutes or more starts a new game.
  - So does an 8-minute or longer gap once a game has run 80 minutes.
  - Groups under 40 photos (warm-ups, post-game shots) merge into the nearest game.
  - Checked against the 8, 15 and 29 Nov game days: 3, 2 and 2 games, all correct.
- **Existing empty folders for that date are filled first, in name order.**
  - Example: `2026-12-06 Game 1 v Hawks`, then `2026-12-06 Game 2 v Kings`.
  - When the owner pre-creates and names folders like this, the opponents are right straight away.
- Otherwise new folders are created as `YYYY-MM-DD Game N`, which has no opponent. Ask the owner for opponent names in the report.
  - The owner renames the folder in Drive, or tells you the names.
  - The site reads `v Opponent` from the folder name.
- **Sanity check before `organise`:**
  - A normal U16 game day is 1 to 3 games of 100 to 600 photos, each roughly 45 to 75 minutes.
  - If the plan looks wrong (one 4-hour game, or 6 games), tune `GAME_GAP_MIN` / `SMALL_GAME` for this run only, then re-run `plan`.
  - In an unattended run, if it still looks wrong, skip `organise`. Run the rest with tagging only, leave the photos loose, and explain in the report. Loose photos still appear on the site as "More photos".

**Fixtures (`schedule.json`): naming the folders**
- The owner sends fixture screenshots (date, tip-off time in AEST, opponent, venue). Add each one to `schedule.json` and merge it to main, so scheduled runs see it.
  - `short` is the name used in the folder, e.g. "Seahawks 1".
  - Set `approx: true` when the tip-off time is a guess.
- When fixtures exist for a date, `plan` matches each time-group of photos to the nearest tip-off. It names the folder `YYYY-MM-DD Game N v <short>`, where N is the game's order that day. A folder already ending in `v <short>` for that date is reused.
- A game day with no fixtures falls back to the empty-folder and `Game N` rules above.
- If photos arrive for a date with no fixture, ask the owner for the fixture in the report.

**download, faces and refs: building each player's face reference**
- Each player's reference is rebuilt every run, from up to 30 of her already-tagged photos (newest games first).
- Faces are clustered (Chinese whispers, 0.45), and her largest cluster becomes her reference.
- Nothing biometric is stored between runs.
- `refs_report.json` shows the nearest other player for each.
  - Two players are known look-alikes, at about 0.29 apart.
  - Matches between that pair deserve a second look on the review sheets.

**blur: parking blurry photos**
- Sharpness is measured on the three largest people in the shot (Laplacian variance).
- A score under **260** means blurry. Those photos move to the private folder "Pirates u16 - blurry (review)" (`1Ku_n9FsWllfm6kZsHe2Av7AMTvc91bPG`) and are not tagged.
- The owner restores any keepers by dragging them back.

**match: tagging players**
A face is tagged as a player only when all three of these hold:
- it is within **0.40** of her reference
- it is at least **0.05** closer to her than to anyone else
- her body box (YOLO11n) covers at least **15 %** of the photo

The owner chose 15 %, so don't loosen it. In the dry run on 80 already-tagged photos, this reproduced the live tags exactly.

**apply: writing the results**
- `addTags` merges the new tags into the private tags JSON. It only adds; it never removes the owner's manual edits.
- Blurry photos are moved.
- The watermark is advanced to the time `pending` ran, so photos uploaded during the run are picked up next time.

**covers: one action thumbnail per folder, rotating through the players**
- Each game folder's card on the site shows one Pirates player in action. The page draws the crest (top left), the photo count, the date and "Game N / v Opponent" over it. The pipeline only stores `{photo, x, y, player}` per folder with the `setCovers` action (Script property `COVERS`, private). x and y are the crop's focus point in percent.
- **Rotation:** albums are walked oldest first. Nobody gets a second cover until every rostered player has had one; then a new round starts. Covers already set are kept, and they count toward the round. `covers --rebuild` re-picks everything.
- Within a round, `covers` tries the unused players with the most solo-tagged photos in that game first.
- **A qualifying shot needs all of these:**
  - her face matches her reference (≤ 0.45)
  - YOLO11n-pose finds her body with both knees and feet in frame
  - a basketball is next to her (COCO "sports ball" ≥ 0.25, detected at 960 px)
  - her body is sharp (≥ 260)
  - she covers 5–55 % of the frame
- **Ranking:** shots are ranked by running action: one foot off the floor, legs bent unevenly mid-stride, stride length. Ball confidence and sharpness add a little.
- **Always look at `covers/sheet.jpg` and `covers/alts.jpg` before `--apply`.** The scores miss things: a set shot instead of running, an opponent filling the frame, a cropped head.
  - `covers_pick <albumId> <n>` swaps in alternate n.
  - `covers_try <albumId> <Player>` re-picks from another player who hasn't had a cover this round.
  - For a portrait photo whose head or ball is cut off, lower that cover's `y` in `covers.json`.
  - The caption covers the bottom ~40 % of the card, so the face and ball should sit in the top 60 %.

## Report back

Keep the report short. Avoid player names if the report goes anywhere shared. Include:
1. Each game the new photos went into: photo count, how many were tagged, how many blurry photos were parked. This comes from `summary.json`. Also say which player got each new folder's cover, and send `covers/sheet.jpg`.
2. Any new `Game N` folders that need an opponent name.
3. The review sheets (`$WORK/review/<Name>.jpg`, numbered, closest match first), sent to the owner with SendUserFile **before** `clean`.
   - Ask them to reply with wrong numbers per player, for example "<player>: 3, 7".
   - To fix a wrong tag, use the gallery's own Tag button on that photo, or look up the photo id in `review/index.json` and update the tags. Keep `index.json` until corrections are done; it holds no faces.
4. Anything skipped or failed, such as moves that failed or photos without capture time left in the root.

## If something's wrong

- **"Apps Script is out of date":** the owner needs to paste the current `scripts/pirates-gallery.gs` into the Apps Script project, keeping their password lines, then choose Deploy → Manage deployments → edit → New version. The `/exec` URL stays the same.
- **`bad_tag_password` / `bad_password`:** the passwords are wrong. Don't guess; ask the owner.
- **Network blocked:** the environment needs these hosts:
  - script.google.com
  - script.googleusercontent.com
  - drive.usercontent.google.com
  - github.com, for the YOLO model download
  - package registries
- **The site still shows old data:** the listing is cached for 5 minutes and the page refreshes in the background. Every automation action already clears the cache.
