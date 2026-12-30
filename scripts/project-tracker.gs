/**
 * Black Star Media — Project tracker backend
 * ==========================================
 * A Google Apps Script web app that powers /projects/ on blackstarmedia.com.au.
 *   - keeps every project in a private Google Sheet in your Drive
 *   - checks the password (stored on Google's side, never in the site code)
 *   - emails reminders for steps and publish dates that are due
 *
 * ─────────────────────────────────────────────────────────────────────────────
 * ONE-TIME SETUP
 * ─────────────────────────────────────────────────────────────────────────────
 * 1. In the Apps Script editor, pick "setup" in the function menu and press Run.
 *    Approve the access Google asks for (your sheets, sending email, timers).
 *    It creates the sheet, starts the reminder timer and emails you a password.
 * 2. Deploy → New deployment → type "Web app":
 *       Execute as:     Me
 *       Who has access: Anyone      (the password is what protects the data)
 *    Copy the Web app URL (/exec).
 * 3. In projects/index.html set   var ENDPOINT = "<that URL>";   commit, push.
 *
 * Forgot the password? Run "resetPassword". A new one is emailed to you and
 * every device is signed out.
 * Editing this code later: Deploy → Manage deployments → edit → New version.
 */

var TZ = "Australia/Brisbane";
var PAGE_URL = "https://blackstarmedia.com.au/projects/";
var MAX_JSON = 45000; // a Sheet cell holds 50,000 characters
var DEFAULTS = { emailTo: "", mode: "due", hour: 8, leadDays: 2 }; // mode: due | daily | off

// ── Setup (run from the editor) ─────────────────────────────────────────────

function setup() {
  var p = props_();
  if (!p.getProperty("SHEET_ID")) {
    var ss = SpreadsheetApp.create("Black Star Media — Project tracker (data)");
    var sh = ss.getSheets()[0];
    sh.setName("projects");
    sh.appendRow(["id", "title", "status", "rev", "updated", "json"]);
    p.setProperty("SHEET_ID", ss.getId());
  }
  if (!p.getProperty("SECRET")) p.setProperty("SECRET", Utilities.getUuid() + Utilities.getUuid());
  if (!p.getProperty("SETTINGS")) {
    var s = copy_(DEFAULTS);
    s.emailTo = Session.getEffectiveUser().getEmail();
    p.setProperty("SETTINGS", JSON.stringify(s));
  }
  ScriptApp.getProjectTriggers().forEach(function (t) {
    if (t.getHandlerFunction() === "sendReminders") ScriptApp.deleteTrigger(t);
  });
  ScriptApp.newTrigger("sendReminders").timeBased().everyHours(1).create();
  if (typeof seed_ === "function" && !p.getProperty("SEEDED")) {
    seed_();
    p.setProperty("SEEDED", "1");
  }
  if (!p.getProperty("PASSWORD_HASH")) resetPassword();
}

function resetPassword() {
  var pw = Utilities.getUuid().replace(/-/g, "").slice(0, 12);
  setPassword_(pw);
  MailApp.sendEmail({
    to: Session.getEffectiveUser().getEmail(),
    subject: "Your project tracker password",
    body: "Password: " + pw + "\n\nOpen: " + PAGE_URL +
      "\n\nYou can change it on the page under Settings."
  });
}

// ── Web app ─────────────────────────────────────────────────────────────────

function doGet() {
  var p = props_();
  return json_({ ok: true, service: "project-tracker", ready: !!(p.getProperty("SHEET_ID") && p.getProperty("PASSWORD_HASH")) });
}

function doPost(e) {
  try {
    var b = JSON.parse((e && e.postData && e.postData.contents) || "{}");
    var p = props_();
    if (!p.getProperty("PASSWORD_HASH")) return json_({ ok: false, error: "not_configured" });

    if (b.action === "login") return json_(login_(b));
    if (!b.token || String(b.token) !== token_()) return json_({ ok: false, error: "signed_out" });

    switch (b.action) {
      case "load":           return json_({ ok: true, projects: readAll_(), settings: settings_() });
      case "saveProject":    return json_(locked_(function () { return save_(b.project); }));
      case "deleteProject":  return json_(locked_(function () { return remove_(String(b.id || "")); }));
      case "saveSettings":   return json_(saveSettings_(b.settings || {}));
      case "changePassword": return json_(changePassword_(b));
      case "sendNow":        return json_(sendNow_());
    }
    return json_({ ok: false, error: "unknown_action" });
  } catch (err) {
    console.error(err);
    return json_({ ok: false, error: "server_error" });
  }
}

function login_(b) {
  var cache = CacheService.getScriptCache();
  var fails = Number(cache.get("fails") || 0);
  if (fails >= 10) return { ok: false, error: "too_many_tries" };
  if (hash_(String(b.password || "").trim()) !== props_().getProperty("PASSWORD_HASH")) {
    cache.put("fails", String(fails + 1), 900);
    Utilities.sleep(1000);
    return { ok: false, error: "bad_password" };
  }
  cache.remove("fails");
  return { ok: true, token: token_(), projects: readAll_(), settings: settings_() };
}

function changePassword_(b) {
  var next = String(b.next || "").trim();
  if (hash_(String(b.current || "").trim()) !== props_().getProperty("PASSWORD_HASH")) return { ok: false, error: "bad_password" };
  if (next.length < 8) return { ok: false, error: "too_short" };
  setPassword_(next);
  return { ok: true, token: token_() };
}

// ── Storage: one row per project ────────────────────────────────────────────

function sheet_() {
  return SpreadsheetApp.openById(props_().getProperty("SHEET_ID")).getSheetByName("projects");
}

function rows_() {
  var sh = sheet_(), n = sh.getLastRow() - 1;
  return n > 0 ? sh.getRange(2, 1, n, 6).getValues() : [];
}

function readAll_() {
  return rows_().filter(function (r) { return r[5]; }).map(function (r) { return JSON.parse(r[5]); });
}

function save_(pr) {
  if (!pr || !/^[a-z0-9-]{4,40}$/i.test(String(pr.id || "")) || !String(pr.title || "").trim() || !Array.isArray(pr.videos)) {
    return { ok: false, error: "bad_project" };
  }
  var rows = rows_(), at = -1, cur = null;
  for (var i = 0; i < rows.length; i++) if (String(rows[i][0]) === pr.id) { at = i + 2; cur = JSON.parse(rows[i][5]); }
  var have = cur ? cur.rev : 0;
  // Someone (another device) saved since this page loaded: hand back the newer copy.
  if (cur && Number(pr.rev || 0) !== have) return { ok: false, error: "conflict", project: cur };
  if (!cur && Number(pr.rev || 0) > 0) return { ok: false, error: "deleted" };
  pr.rev = have + 1;
  pr.updated = new Date().toISOString();
  var text = JSON.stringify(pr);
  if (text.length > MAX_JSON) return { ok: false, error: "too_big" };
  var row = [pr.id, "'" + pr.title, pr.status === "finished" ? "finished" : "active", pr.rev, pr.updated, text];
  if (at > 0) sheet_().getRange(at, 1, 1, 6).setValues([row]);
  else sheet_().appendRow(row);
  return { ok: true, rev: pr.rev, updated: pr.updated };
}

function remove_(id) {
  var rows = rows_();
  for (var i = 0; i < rows.length; i++) if (String(rows[i][0]) === id) { sheet_().deleteRow(i + 2); break; }
  return { ok: true };
}

// ── Reminders ───────────────────────────────────────────────────────────────

function settings_() {
  var s = copy_(DEFAULTS), saved = JSON.parse(props_().getProperty("SETTINGS") || "{}");
  for (var k in saved) s[k] = saved[k];
  return s;
}

function saveSettings_(n) {
  var s = settings_();
  if (!/^[^\s@,;]+@[^\s@,;]+\.[^\s@,;]+$/.test(String(n.emailTo || ""))) return { ok: false, error: "bad_email" };
  s.emailTo = String(n.emailTo);
  s.mode = ["due", "daily", "off"].indexOf(n.mode) >= 0 ? n.mode : s.mode;
  s.hour = clamp_(n.hour, 5, 21, s.hour);
  s.leadDays = clamp_(n.leadDays, 0, 14, s.leadDays);
  props_().setProperty("SETTINGS", JSON.stringify(s));
  return { ok: true, settings: s };
}

// Runs every hour; sends at most once a day, on weekdays, from the chosen hour.
function sendReminders() {
  var s = settings_(), now = new Date(), p = props_();
  if (s.mode === "off") return;
  var today = Utilities.formatDate(now, TZ, "yyyy-MM-dd");
  if (Number(Utilities.formatDate(now, TZ, "u")) > 5) return;
  if (Number(Utilities.formatDate(now, TZ, "H")) < s.hour) return;
  if (p.getProperty("LAST_SENT") === today) return;
  var d = digest_(readAll_(), today, s.leadDays);
  if (d.active.length && (s.mode === "daily" || d.items.length)) mail_(s, d, today);
  p.setProperty("LAST_SENT", today);
}

function sendNow_() {
  var s = settings_(), today = Utilities.formatDate(new Date(), TZ, "yyyy-MM-dd");
  mail_(s, digest_(readAll_(), today, s.leadDays), today);
  return { ok: true, to: s.emailTo };
}

// What is due (steps and publish dates), and where each active project is up to.
function digest_(projects, today, lead) {
  var limit = addDays_(today, lead), items = [];
  var active = projects.filter(function (p) { return p.status !== "finished" && !p.mute; });
  var lines = active.map(function (p) {
    var done = 0, next = "";
    p.videos.forEach(function (v) {
      var left = v.tasks.filter(function (t) { return !t.done; });
      if (v.tasks.length && !left.length) done++;
      if (!next && left.length) next = (p.videos.length > 1 ? v.title + ": " : "") + left[0].text;
      left.forEach(function (t) {
        if (t.due && t.due <= limit) items.push({ due: t.due, text: t.text, where: p.title + " / " + v.title });
      });
      var unpublished = left.some(function (t) { return t.stage === "publish"; });
      if (v.due && unpublished && v.due <= limit) items.push({ due: v.due, text: "Publish date", where: p.title + " / " + v.title });
    });
    return { title: p.title, done: done, total: p.videos.length, next: next || "All steps ticked. Ready to finish." };
  });
  items.sort(function (a, b) { return a.due < b.due ? -1 : a.due > b.due ? 1 : 0; });
  return { items: items, active: lines };
}

function mail_(s, d, today) {
  var n = d.items.length;
  var subject = n ? n + (n === 1 ? " video step needs" : " video steps need") + " attention" : "Your video projects";
  var text = [], html = [];
  if (n) {
    text.push("DUE"); html.push("<h3>Due</h3><ul>");
    d.items.forEach(function (i) {
      var when = i.due < today ? "overdue since " + nice_(i.due) : i.due === today ? "today" : nice_(i.due);
      text.push("- " + i.text + " (" + i.where + ") " + when);
      html.push("<li><b>" + esc_(i.text) + "</b>, " + esc_(when) + "<br><span style='color:#666'>" + esc_(i.where) + "</span></li>");
    });
    html.push("</ul>");
  }
  text.push("", "PROJECTS"); html.push("<h3>Projects</h3><ul>");
  if (!d.active.length) { text.push("No active projects."); html.push("<li>No active projects.</li>"); }
  d.active.forEach(function (a) {
    text.push("- " + a.title + ": " + a.done + "/" + a.total + " videos done. Next: " + a.next);
    html.push("<li><b>" + esc_(a.title) + "</b>: " + a.done + "/" + a.total + " videos done<br>Next: " + esc_(a.next) + "</li>");
  });
  html.push("</ul><p><a href='" + PAGE_URL + "'>Open the tracker</a></p>");
  text.push("", PAGE_URL);
  MailApp.sendEmail({ to: s.emailTo, subject: subject, body: text.join("\n"), htmlBody: html.join(""), name: "Project tracker" });
}

// ── Helpers ─────────────────────────────────────────────────────────────────

function props_() { return PropertiesService.getScriptProperties(); }
function copy_(o) { return JSON.parse(JSON.stringify(o)); }
function clamp_(v, lo, hi, dflt) { v = parseInt(v, 10); return isNaN(v) ? dflt : Math.min(hi, Math.max(lo, v)); }
function esc_(t) { return String(t).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"); }
function b64_(bytes) { return Utilities.base64EncodeWebSafe(bytes); }
function hash_(pw) { return b64_(Utilities.computeHmacSha256Signature("pw:" + pw, props_().getProperty("SECRET"))); }
function setPassword_(pw) { props_().setProperty("PASSWORD_HASH", hash_(pw)); }
// Derived from the password, so changing the password signs every device out.
function token_() { return b64_(Utilities.computeHmacSha256Signature("token:" + props_().getProperty("PASSWORD_HASH"), props_().getProperty("SECRET"))); }
function addDays_(ymd, n) { var a = ymd.split("-"); return new Date(Date.UTC(+a[0], a[1] - 1, +a[2] + n)).toISOString().slice(0, 10); }
function nice_(ymd) { var a = ymd.split("-"); return +a[2] + " " + ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"][a[1] - 1]; }
function locked_(fn) { var l = LockService.getScriptLock(); l.waitLock(20000); try { var r = fn(); SpreadsheetApp.flush(); return r; } finally { l.releaseLock(); } }
function json_(o) { return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON); }
