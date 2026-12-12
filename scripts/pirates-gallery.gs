/**
 * Black Star Media — Southwest Metro Pirates U16 Gallery backend
 * ===============================================================
 * A Google Apps Script web app that powers /pirates/ on blackstarmedia.com.au.
 *
 * The page sends the team password here. If it matches, this script lists the
 * team's Google Drive folder and returns the albums as JSON:
 *   - every SUBFOLDER of the root folder is one album (one game / event)
 *   - name subfolders "YYYY-MM-DD Title", e.g. "2026-11-15 vs Northside Hornets",
 *     so they sort newest-first and show a proper date
 *   - photos/videos sitting directly in the root folder go into "More photos"
 *
 * The password lives in Script Properties on Google's side, never in the site
 * code, so it can't be read from the page source.
 *
 * ─────────────────────────────────────────────────────────────────────────────
 * ONE-TIME SETUP
 * ─────────────────────────────────────────────────────────────────────────────
 * 1. script.google.com → New project. Paste this whole file in (Code.gs).
 *    Name it "Black Star — Pirates Gallery".
 * 2. Set the password, EITHER:
 *      a) type it into CONFIG.PASSWORD below (only in your Apps Script copy —
 *         never commit it to the public repo), OR
 *      b) Project Settings (gear) → Script properties → GALLERY_PASSWORD.
 *    A Script property, if present, wins.
 * 3. Deploy → New deployment → type "Web app":
 *       Execute as:     Me (your account)
 *       Who has access: Anyone
 *    Click Deploy, authorise Drive (read-only) access, COPY the Web app URL (/exec).
 * 4. In pirates/index.html find:
 *       var ENDPOINT = "PASTE_YOUR_APPS_SCRIPT_WEB_APP_URL_HERE";
 *    Replace the placeholder with the URL. Commit and push. Done.
 *
 * Check it: open the /exec URL in a browser. You should see
 *   "service":"pirates-gallery", "passwordSet":true, "folderOk":true
 *
 * Changing the password later: edit CONFIG.PASSWORD and deploy a new version
 * (or edit the Script property — no redeploy needed for that).
 * Editing THIS code later: Deploy → Manage deployments → edit → New version
 * (keeps the same /exec URL).
 *
 * Drive sharing: the root folder must be "Anyone with the link can view".
 * Files added inside it inherit that, which is what lets the page show them.
 */

var CONFIG = {
  ROOT_FOLDER_ID: "18V0NO9Me4r8NFBcfgkihZS91B6iofCcu",
  // Private Drive JSON {"Name": [photoId, ...]} produced by the face-grouping step.
  // Lives OUTSIDE the shared gallery folder so only the owner can read it.
  // Looked up by name (newest non-trashed copy wins), so re-running the tagging
  // only needs a new file with this name — no script redeploy.
  PLAYERS_FILE_NAME: "Pirates gallery - player tags (private).json",
  PASSWORD: "", // set in your Apps Script copy only — do NOT commit the real value
  // Separate password for adding/removing player tags. Set it here in your
  // Apps Script copy (never commit it) or as Script property TAG_PASSWORD.
  // Blank = tagging disabled.
  TAG_PASSWORD: "",
  // Private folder (outside the shared gallery) where blurry photos are parked for review.
  BLURRY_FOLDER_ID: "1Ku_n9FsWllfm6kZsHe2Av7AMTvc91bPG",
  LOOSE_ALBUM_TITLE: "More photos",
  CACHE_SECONDS: 300 // listing is cached for 5 min to keep the page fast
};

// ─────────────────────────────────────────────────────────────────────────────

// Health check: open the /exec URL in a browser to see whether setup is complete.
function doGet() {
  var folderOk = false;
  try { DriveApp.getFolderById(CONFIG.ROOT_FOLDER_ID).getName(); folderOk = true; } catch (_) {}
  return json_({ ok: true, service: "pirates-gallery", passwordSet: !!getPassword_(), folderOk: folderOk });
}

function getPassword_() {
  var prop = PropertiesService.getScriptProperties().getProperty("GALLERY_PASSWORD");
  return String(prop || CONFIG.PASSWORD || "").trim();
}

function doPost(e) {
  try {
    var body = {};
    if (e && e.postData && e.postData.contents) {
      try { body = JSON.parse(e.postData.contents); } catch (_) { body = {}; }
    }

    var expected = getPassword_();
    if (!expected) return json_({ ok: false, error: "not_configured" });

    var given = String(body.password || "").trim().toLowerCase();
    if (!given || given !== String(expected).trim().toLowerCase()) {
      Utilities.sleep(1200); // slow down guessing
      return json_({ ok: false, error: "bad_password" });
    }

    if (body.action === "checkTagPassword") {
      return json_(tagAuthError_(body) || { ok: true });
    }
    if (body.action === "setTags") {
      return json_(tagAuthError_(body) || setTags_(String(body.photo || ""), body.players));
    }
    // Automation actions used by the scheduled "new uploads" check (tag password required).
    if (body.action === "pending") return json_(tagAuthError_(body) || pending_());
    if (body.action === "organise") return json_(tagAuthError_(body) || organise_(body));
    if (body.action === "addTags") return json_(tagAuthError_(body) || addTags_(body.tags));
    if (body.action === "markProcessed") return json_(tagAuthError_(body) || markProcessed_(body.until));
    if (body.action === "setCovers") return json_(tagAuthError_(body) || setCovers_(body.covers));
    if (body.action === "setResults") return json_(tagAuthError_(body) || setResults_(body.results));
    if (body.action === "setTop5") return json_(tagAuthError_(body) || setTop5_(body.top5));

    var albums = getAlbums_(), covers = loadCovers_(), results = loadResults_();
    albums.forEach(function (a) {
      if (covers[a.id]) a.cover = covers[a.id];
      if (results[a.id]) a.result = results[a.id];
    });
    return json_({ ok: true, albums: albums, roster: Object.keys(loadTags_().tags), top5: loadTop5_(),
                   updated: new Date().toISOString() });
  } catch (err) {
    console.error(err);
    return json_({ ok: false, error: "server_error", detail: String((err && err.message) || err) });
  }
}

function getAlbums_() {
  var cache = CacheService.getScriptCache();
  var cached = cache.get("albums");
  if (cached) return JSON.parse(cached);

  var root = DriveApp.getFolderById(CONFIG.ROOT_FOLDER_ID);
  var albums = [];

  var folders = root.getFolders();
  while (folders.hasNext()) {
    // Empty game folders are listed too, so a new game shows as "Photos coming soon".
    albums.push(buildAlbum_(folders.next()));
  }

  var loose = listMedia_(root);
  if (loose.length) {
    albums.push({
      id: "more",
      title: CONFIG.LOOSE_ALBUM_TITLE,
      date: "",
      url: root.getUrl(),
      items: loose
    });
  }

  // Newest first; undated albums ("More photos") last.
  albums.sort(function (a, b) {
    if (a.date === b.date) return a.title.localeCompare(b.title);
    if (!a.date) return 1;
    if (!b.date) return -1;
    return a.date < b.date ? 1 : -1;
  });

  var out = JSON.stringify(albums);
  if (out.length < 95000) cache.put("albums", out, CONFIG.CACHE_SECONDS);
  return albums;
}

function buildAlbum_(folder) {
  var name = folder.getName().trim();
  var m = name.match(/^(\d{4}-\d{2}-\d{2})[\s_\-–—:]*(.*)$/);
  var date = m ? m[1] : Utilities.formatDate(folder.getDateCreated(), "Australia/Brisbane", "yyyy-MM-dd");
  var title = (m ? m[2] : name) || "Game day";
  return {
    id: folder.getId(),
    title: title,
    date: date,
    url: folder.getUrl(),
    items: listMedia_(folder)
  };
}

// photoId -> ["Name", ...]; empty map if the tags file is missing/unreadable.
// ---------- player tags (private Drive JSON: {"Name": [photoId, ...]}) ----------

// Newest non-trashed file with the configured name; {file: null, tags: {}} if none.
function loadTags_() {
  var out = { file: null, tags: {} };
  if (!CONFIG.PLAYERS_FILE_NAME) return out;
  try {
    var it = DriveApp.getFilesByName(CONFIG.PLAYERS_FILE_NAME);
    while (it.hasNext()) {
      var f = it.next();
      if (f.isTrashed()) continue;
      if (!out.file || f.getLastUpdated() > out.file.getLastUpdated()) out.file = f;
    }
    if (out.file) out.tags = JSON.parse(out.file.getBlob().getDataAsString());
  } catch (err) { console.error("player tags unreadable", err); }
  return out;
}

var PLAYER_INDEX_ = null;
function playerIndex_() {
  if (PLAYER_INDEX_) return PLAYER_INDEX_;
  PLAYER_INDEX_ = {};
  var tags = loadTags_().tags;
  Object.keys(tags).forEach(function (name) {
    tags[name].forEach(function (id) { (PLAYER_INDEX_[id] = PLAYER_INDEX_[id] || []).push(name); });
  });
  return PLAYER_INDEX_;
}

function tagPassword_() {
  var prop = PropertiesService.getScriptProperties().getProperty("TAG_PASSWORD");
  return String(prop || CONFIG.TAG_PASSWORD || "").trim();
}

// null when the request carries the right tagging password, else an error payload.
function tagAuthError_(body) {
  var expected = tagPassword_();
  if (!expected) return { ok: false, error: "tagging_disabled" };
  if (String(body.tagPassword || "").trim() !== expected) {
    Utilities.sleep(1200);
    return { ok: false, error: "bad_tag_password" };
  }
  return null;
}

// Replace the full list of players tagged in one photo. New names join the roster.
function setTags_(photoId, players) {
  if (!inGallery_(photoId)) return { ok: false, error: "bad_photo" };

  var names = [];
  (Array.isArray(players) ? players : []).forEach(function (n) {
    n = cleanName_(n);
    if (n && names.indexOf(n) < 0) names.push(n);
  });

  var lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    var t = loadTags_(), tags = t.tags;
    Object.keys(tags).forEach(function (name) {
      tags[name] = tags[name].filter(function (id) { return id !== photoId; });
    });
    names.forEach(function (name) {
      (tags[name] = tags[name] || []).push(photoId);
    });
    var json = JSON.stringify(tags);
    if (t.file) t.file.setContent(json);
    else DriveApp.createFile(CONFIG.PLAYERS_FILE_NAME, json, "application/json"); // created private in My Drive
    CacheService.getScriptCache().remove("albums");
    return { ok: true, photo: photoId, players: names, roster: Object.keys(tags) };
  } finally {
    lock.releaseLock();
  }
}

function cleanName_(n) {
  n = String(n || "").replace(/\s+/g, " ").trim();
  return /^[A-Za-z][A-Za-z '\-]{0,29}$/.test(n) ? n : "";
}

var ID_RE_ = /^[A-Za-z0-9_-]{10,}$/;

// True when the file sits in the gallery root or one of its game folders.
function inGallery_(fileId) {
  if (!ID_RE_.test(String(fileId || ""))) return false;
  try {
    var parents = DriveApp.getFileById(fileId).getParents();
    while (parents.hasNext()) {
      var p = parents.next();
      if (p.getId() === CONFIG.ROOT_FOLDER_ID) return true;
      var gp = p.getParents();
      while (gp.hasNext()) if (gp.next().getId() === CONFIG.ROOT_FOLDER_ID) return true;
    }
  } catch (_) {}
  return false;
}

// ---------- automation: the scheduled new-uploads check ----------

function mediaOf_(it, folder, after) {
  var out = [];
  while (it.hasNext()) {
    var f = it.next(), mime = f.getMimeType() || "";
    if (mime.indexOf("image/") !== 0 && mime.indexOf("video/") !== 0) continue;
    if (f.isTrashed()) continue;
    if (after && f.getDateCreated().getTime() <= after) continue;
    out.push({ id: f.getId(), name: f.getName(), mime: mime, created: f.getDateCreated().toISOString(),
               folderId: folder ? folder.getId() : CONFIG.ROOT_FOLDER_ID, folderName: folder ? folder.getName() : "" });
  }
  return out;
}

// What needs processing: every photo loose in the root folder, plus photos added to
// game folders since the last processed run (Script property LAST_PROCESSED).
function pending_() {
  var since = PropertiesService.getScriptProperties().getProperty("LAST_PROCESSED") || "";
  var after = since ? new Date(since + "Z").getTime() : 0;   // LAST_PROCESSED is UTC, no zone suffix
  if (isNaN(after)) after = 0;
  var root = DriveApp.getFolderById(CONFIG.ROOT_FOLDER_ID);
  var out = { ok: true, since: since || null, now: new Date().toISOString(),
              loose: mediaOf_(root.getFiles(), null), inFolders: [], folders: [] };
  var fs = root.getFolders();
  while (fs.hasNext()) {
    var f = fs.next();
    out.folders.push({ id: f.getId(), name: f.getName(), empty: !f.getFiles().hasNext() });
    // Filter by date here rather than with a Drive search query: Drive started
    // rejecting the "createdDate > ..." query ("Invalid argument: q") in Dec 2026.
    if (after) out.inFolders = out.inFolders.concat(mediaOf_(f.getFiles(), f, after));
  }
  return out;
}

// {createFolders: ["YYYY-MM-DD Game 1", ...], moves: [{id, to}]}. Folders are created in the
// gallery root (an existing one with the same name is reused). Moves may only go to the root,
// a game folder or the blurry-review folder. Stops after ~4.5 min; call again for the rest.
function organise_(body) {
  var root = DriveApp.getFolderById(CONFIG.ROOT_FOLDER_ID), start = Date.now();
  var folders = {}, byName = {}, fs = root.getFolders();
  while (fs.hasNext()) { var f = fs.next(); folders[f.getId()] = f; byName[f.getName()] = f; }
  folders[CONFIG.ROOT_FOLDER_ID] = root;
  if (CONFIG.BLURRY_FOLDER_ID) folders[CONFIG.BLURRY_FOLDER_ID] = DriveApp.getFolderById(CONFIG.BLURRY_FOLDER_ID);

  var created = {};
  (body.createFolders || []).forEach(function (name) {
    name = String(name || "").replace(/\s+/g, " ").trim();
    if (!/^\d{4}-\d{2}-\d{2} [A-Za-z0-9 '\-.]{1,60}$/.test(name)) return;
    var f = byName[name] || root.createFolder(name);
    byName[name] = folders[f.getId()] = f; created[name] = f.getId();
  });

  var moved = 0, failed = [], moves = body.moves || [], i = 0;
  for (; i < moves.length; i++) {
    if (Date.now() - start > 270000) break;
    var m = moves[i], dest = folders[String(m && m.to)];
    if (!dest || !inGallery_(m.id)) { failed.push(m && m.id); continue; }
    try { DriveApp.getFileById(m.id).moveTo(dest); moved++; } catch (e) { failed.push(m.id); }
  }
  CacheService.getScriptCache().remove("albums");
  return { ok: true, folders: created, moved: moved, failed: failed, remaining: moves.length - i };
}

// Merge {"Name": [photoId, ...]} into the private tags file (adds only; never removes).
// New names join the end of the roster.
function addTags_(add) {
  if (!add || typeof add !== "object") return { ok: false, error: "bad_tags" };
  var lock = LockService.getScriptLock();
  lock.waitLock(20000);
  try {
    var t = loadTags_(), tags = t.tags, added = 0;
    Object.keys(add).forEach(function (raw) {
      var name = cleanName_(raw);
      if (!name || !Array.isArray(add[raw])) return;
      var have = {}; (tags[name] = tags[name] || []).forEach(function (id) { have[id] = 1; });
      add[raw].forEach(function (id) {
        id = String(id || "");
        if (ID_RE_.test(id) && !have[id]) { tags[name].push(id); have[id] = 1; added++; }
      });
    });
    var json = JSON.stringify(tags);
    if (t.file) t.file.setContent(json);
    else DriveApp.createFile(CONFIG.PLAYERS_FILE_NAME, json, "application/json");
    CacheService.getScriptCache().remove("albums");
    var counts = {}; Object.keys(tags).forEach(function (n) { counts[n] = tags[n].length; });
    return { ok: true, added: added, counts: counts };
  } finally {
    lock.releaseLock();
  }
}

// ---------- album covers: {albumId: {photo, x, y, player}} in Script property COVERS ----------
// Chosen by the pipeline's covers step; x/y = focus point (percent) for the cover crop.

function loadCovers_() {
  try { return JSON.parse(PropertiesService.getScriptProperties().getProperty("COVERS") || "{}"); }
  catch (_) { return {}; }
}

// Merge {albumId: {photo, x, y, player} | null}; null removes that album's cover.
function setCovers_(covers) {
  if (!covers || typeof covers !== "object") return { ok: false, error: "bad_covers" };
  var all = loadCovers_(), set = 0;
  Object.keys(covers).forEach(function (albumId) {
    var c = covers[albumId];
    if (!ID_RE_.test(albumId)) return;
    if (c === null) { delete all[albumId]; return; }
    if (!c || !inGallery_(c.photo)) return;
    var num = function (v) { v = Number(v); return isFinite(v) ? Math.max(0, Math.min(100, Math.round(v))) : 50; };
    all[albumId] = { photo: String(c.photo), x: num(c.x), y: num(c.y), player: cleanName_(c.player) };
    set++;
  });
  PropertiesService.getScriptProperties().setProperty("COVERS", JSON.stringify(all));
  return { ok: true, set: set, covers: all };
}

// ---------- game results: {albumId: {us, them, top: [{name, pts}]}} in Script property RESULTS ----------
// Final score and our top scorer(s), from the Basketball Connect scorecard. Private like everything else.
// Each game's Pirates box score sits in Script property STATS_<albumId>:
//   [{name, no, pts, ft, p2, p3, pf, tf}]  (ft/p2/p3 = shots made; pf/tf = personal/technical fouls)
// and comes back as result.players.
function loadResults_() {
  var props = PropertiesService.getScriptProperties().getProperties(), all = {};
  try { all = JSON.parse(props.RESULTS || "{}"); } catch (_) { all = {}; }
  Object.keys(all).forEach(function (albumId) {
    if (!props["STATS_" + albumId]) return;
    try { all[albumId].players = JSON.parse(props["STATS_" + albumId]); } catch (_) {}
  });
  return all;
}

// Merge {albumId: {us, them, top, players?} | null}; null removes that album's result and box score.
function setResults_(results) {
  if (!results || typeof results !== "object") return { ok: false, error: "bad_results" };
  var props = PropertiesService.getScriptProperties();
  var all = loadResults_(), set = 0;
  Object.keys(all).forEach(function (id) { delete all[id].players; }); // RESULTS holds scores only
  var pts = function (v) { v = Math.round(Number(v)); return isFinite(v) && v >= 0 && v < 1000 ? v : null; };
  Object.keys(results).forEach(function (albumId) {
    var r = results[albumId];
    if (!ID_RE_.test(albumId)) return;
    if (r === null) { delete all[albumId]; props.deleteProperty("STATS_" + albumId); return; }
    if (!r || pts(r.us) === null || pts(r.them) === null) return;
    var top = (Array.isArray(r.top) ? r.top : []).map(function (t) {
      return t && cleanName_(t.name) ? { name: cleanName_(t.name), pts: pts(t.pts) } : null;
    }).filter(Boolean).slice(0, 3);
    all[albumId] = { us: pts(r.us), them: pts(r.them), top: top };
    // Optional per-player box score (Pirates only). Kept in its own property per game
    // (STATS_<albumId>) so the 9 KB property limit never caps how many games fit.
    if (Array.isArray(r.players)) {
      var rows = r.players.map(function (s) {
        if (!s || !cleanName_(s.name)) return null;
        var row = { name: cleanName_(s.name) };
        ["no", "pts", "ft", "p2", "p3", "pf", "tf"].forEach(function (k) { row[k] = pts(s[k]); });
        return row;
      }).filter(Boolean).slice(0, 20);
      if (rows.length) props.setProperty("STATS_" + albumId, JSON.stringify(rows));
      else props.deleteProperty("STATS_" + albumId);
    }
    set++;
  });
  props.setProperty("RESULTS", JSON.stringify(all));
  CacheService.getScriptCache().remove("albums");
  return { ok: true, set: set, results: all };
}

// ---------- Top 5 per player: {name: [{photo, x, y}]} in Script property TOP5 ----------
// Each player's five best action shots (her face clear, ball in hand or in frame), picked by the pipeline.
function loadTop5_() {
  try { return JSON.parse(PropertiesService.getScriptProperties().getProperty("TOP5") || "{}"); }
  catch (_) { return {}; }
}

// Merge {name: [{photo, x, y}, ...] | null}; null removes that player's Top 5.
function setTop5_(top5) {
  if (!top5 || typeof top5 !== "object") return { ok: false, error: "bad_top5" };
  var all = loadTop5_(), set = 0;
  var num = function (v) { v = Number(v); return isFinite(v) ? Math.max(0, Math.min(100, Math.round(v))) : 50; };
  Object.keys(top5).forEach(function (raw) {
    var name = cleanName_(raw), list = top5[raw];
    if (!name) return;
    if (list === null) { delete all[name]; return; }
    if (!Array.isArray(list)) return;
    all[name] = list.filter(function (c) { return c && inGallery_(String(c.photo || "")); }).slice(0, 5)
      .map(function (c) { return { photo: String(c.photo), x: num(c.x), y: num(c.y) }; });
    set++;
  });
  PropertiesService.getScriptProperties().setProperty("TOP5", JSON.stringify(all));
  return { ok: true, set: set, top5: all };
}

function markProcessed_(until) {
  var d = new Date(String(until || ""));
  if (isNaN(d.getTime())) return { ok: false, error: "bad_time" };
  var iso = Utilities.formatDate(d, "UTC", "yyyy-MM-dd'T'HH:mm:ss");
  PropertiesService.getScriptProperties().setProperty("LAST_PROCESSED", iso);
  return { ok: true, since: iso };
}

function listMedia_(folder) {
  var items = [], tags = playerIndex_();
  var files = folder.getFiles();
  while (files.hasNext()) {
    var f = files.next();
    var mime = f.getMimeType() || "";
    var type = mime.indexOf("image/") === 0 ? "image" : mime.indexOf("video/") === 0 ? "video" : "";
    if (!type) continue;
    var item = { id: f.getId(), type: type, name: f.getName() };
    if (tags[item.id]) item.players = tags[item.id];
    items.push(item);
  }
  // Camera file names (IMG_0001…) sort into shooting order.
  items.sort(function (a, b) {
    return a.name.localeCompare(b.name, undefined, { numeric: true });
  });
  return items;
}

function json_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}
