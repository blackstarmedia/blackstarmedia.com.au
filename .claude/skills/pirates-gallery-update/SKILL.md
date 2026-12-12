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
python3 $S/gallery.py numbers      # jersey numbers, learned from the reference photos
python3 $S/gallery.py blur
python3 $S/gallery.py match
python3 $S/gallery.py review
python3 $S/gallery.py apply
python3 $S/gallery.py covers       # cover for each folder that has none yet (see "Covers")
#   look at $WORK/covers/sheet.jpg and covers/alts.jpg; fix with covers_pick / covers_try
python3 $S/gallery.py covers --apply
python3 $S/gallery.py top5 --new   # refresh Top 5 for players tagged in this run (see "Top 5")
#   look at $WORK/top5/<Name>.jpg
python3 $S/gallery.py top5 --apply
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

**numbers and match: tagging players by face and jersey number**
- **Owner's roster first:** if env `PIRATES_NUMBERS` is set (`Name:12,Name:7,...`, kept only in the scheduled task's private prompt), `numbers` uses it as-is.
- **Otherwise:** `numbers` reads the jersey number on every reference photo, using RapidOCR on the torso of each YOLO body box, front or back.
  - Each player's number is the one read most often on her own tagged photos.
  - It is only trusted when at least half the reads agree, there are at least 4 reads, and no other player claims that number.
  - The roster numbers aren't stored anywhere permanent; they're relearned each run.
- **Numbers can change between games.** The team switched to new jerseys from 29 Nov, and two players' numbers changed with them. The owner's roster in the scheduled task is the current kit. So `match` starts each game from the roster, then switches a player to the number her face-confirmed photos in that game clearly show (≥ 3 reads, ≥ 60 %) for that game only.
- `match` scans every sharp new photo once and decides with three rules. In every rule, her body box must cover at least **12 %** of the photo.

| Rule | Face | Number | Extra |
|---|---|---|---|
| `face` | within **0.40** of her reference and ≥ **0.05** closer than anyone else | if a trusted number clearly belongs to a teammate, the tag is vetoed | — |
| `face+number` | weaker, < **0.46** | must read her own number | — |
| `number` | no usable face (e.g. back to camera) | her number read clearly (≥ 0.70) | torso within 60 RGB of this game's Pirates kit colour, learned from that game's confirmed face matches; this keeps out opponents with the same number |
| `burst` | none needed; any visible face must still look like her (< 0.46) | must not read a teammate's or opponent's number | see below |

**Burst rule (owner's idea):**
- Frames shot within **2 s** of a burst's first frame (EXIF time plus sub-seconds; `times.json`) are one burst of the same action.
- A player identified in one frame (by face or number) is followed frame by frame. Her body box must move < 8 % of the frame and change size by < 1.5×. She's tagged in the burst's other frames, even with her back to the camera.
- The trail stops at a body that is someone else, or that isn't in this game's Pirates kit colour.
  - The kit check matters. The first version had no colour check, and tags slid onto opponents guarding her.
- Leave-one-out on existing tags: 95 % of burst tags were right. On the 6 Dec back-fill, the rule added 137 tags on top of 162 from face and number.

- The owner set the body-size rule over time: 30 → 20 → 15 → 12 %. The last change was on 6 Dec, to include players further from the camera. Don't change it without asking.
- The face thresholds are unchanged from the first games. At 15 %, a dry run on 80 already-tagged photos reproduced the live tags exactly.
- The reader only reads a number for about 7 % of the people in a photo. The number mostly helps at the edges; the face does most of the work.
- Review sheets mark how each tag was made: no label = face, `#N+face`, `#N only`, or `burst`. Number-only tiles show the torso, because there's no face.

**Manual tagging: the gallery's Untagged view**
- The Players row on the site ends with an **Untagged** chip. It shows every photo nobody is tagged in, grouped by game.
- The owner tags from the viewer's Tag button. Each save goes straight into the private tags JSON, so the gallery updates at once. The viewer then moves on to the next photo.
- **"No Pirates player in this photo"** saves the reserved tag `No player`. That takes the photo off the list without tagging anyone.
  - `gallery.py listing()` strips `No player`, so it never becomes a "player": no reference, no cover, no review sheet.
- Hand tags are the best references. The next run's `refs` builds each player's face reference from her newest tagged photos, so manual tags improve the automatic matching.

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

## Top 5: each player's highlight shots

- Each player's page on the site opens with a **Top 5** section: her five best action shots, ranked. The first is large. Tapping one opens it in the viewer.
- The picks are stored as `{name: [{photo, x, y}]}` with the `setTop5` action (Script property `TOP5`, private). x and y are the crop focus, between her face and the ball.
- **A qualifying shot needs all of these:**
  - her face clearly matches her reference (≤ 0.40), the same bar as a face tag
  - her face is prominent: at least 3 % of the photo's width
  - her face is sharp (≥ 45 on the tight face crop; faces are smooth, so this scale is much lower than the body's 260)
  - a basketball is in the frame (COCO "sports ball" ≥ 0.20, at 960 px)
- **Ranking:**
  - ball in her hands (within reach of a wrist, from YOLO11n-pose) counts most
  - then face size, face sharpness, how sure the face match is, and ball confidence
- **Variety:** no two picks within 30 s of each other (one per burst or play), and at most 2 from one game.
- `top5` scores up to 90 of each player's tagged photos, fewest other players first, spread over all her games. That takes about 20 minutes for the whole team.
- `top5 --new` (scheduled runs) only re-scores each player's current five plus her photos tagged in this run, so the five can only get better.
- Look at `top5/<Name>.jpg` before `--apply`. If a pick is wrong (an opponent's ball, an awkward face), remove it from `top5.json` and re-run with `--apply`.
  - A player with fewer than 5 gets a second, slightly relaxed pass: face ≤ 0.45, width ≥ 2 %, sharpness ≥ 35. The ball rule stays. Those picks are marked `relaxed` in `top5.json`; check them closely.
  - Fewer than 5 after that means she had fewer qualifying shots. Her section shows what there is.
- The page only shows picks still tagged to her, so un-tagging a photo also removes it from her Top 5.

## Game results: final score and top scorer

- Each game card and game page shows `W 88–65 · Top scorer: <name> 24`. The data comes from the web app's `RESULTS` Script property (private, via `setResults`), never the repo, because it names a player.
- Source: the owner's Basketball Connect app (scorecard tab). Its sites are blocked from cloud sessions, so the owner sends screenshots.
- To set one: `python3 $S/gallery.py results <albumId> <our score> <their score> <Name>:<pts>`. List joint top scorers one after another. Album ids come from `albums.json` (after any `listing()`, e.g. `pending`).

### Scoreboard: Pirates player stats per game

- Each game page shows a scoreboard: the final score and a Pirates-only box score (#, player, PTS, FT, 2P, 3P, PF, TF, team totals, top scorer starred, 5 fouls in red). Opponent players are never added.
- The box score is stored privately per game in Script property `STATS_<albumId>` (via `setResults` with `players`), returned as `result.players`. Never in the repo.
- To set games: write `$WORK/stats.json` (format in `gallery.py stats --help` docstring, gallery short names, jersey number per game) and run `python3 $S/gallery.py stats $WORK/stats.json`. It also sets the score and top scorer, and refuses to send a game whose player points don't add up to the score or whose shots don't make each player's points.
- The scorecard's FT / 2P / 3P columns show shots **made** (e.g. "5 – 5"), not attempts, so there are no percentages.
- Map app names to gallery names carefully, from the app's full name to the roster's short name or nickname (check the jersey number when the first names differ).
- Use the gallery short name for the scorer; the app shows full names. Final scores can also go in `schedule.json` as the fixture's `result`.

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
