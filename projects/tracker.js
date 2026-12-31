/* AI MegaVault project tracker. Data and reminders: scripts/project-tracker.gs */
(function () {
  "use strict";
  var DEMO = /[?&]demo\b/.test(location.search);
  var LIVE = ENDPOINT.indexOf("http") === 0;
  var KEY = "bsm-projects";

  // Stages follow the yt-content-engine workflow, prep step included.
  var STAGES = [["idea", "Idea"], ["script", "Script"], ["prep", "Prep"], ["film", "Film or build"], ["edit", "Edit"],
    ["package", "Title and thumbnail"], ["publish", "Publish"], ["review", "Promote and review"]];
  var STEPS = {
    video: {
      idea: ["Lock the topic and angle", "Check there is demand for it"],
      script: ["Write the script"],
      prep: ["Fact check the script", "Choose the intro", "Write the Shorts to film in the same session"],
      film: ["Film the main video", "Record the screen", "Film the Shorts"],
      edit: ["First draft edit", "Watch it and list the fixes", "Approve the final"],
      package: ["Choose the title", "Make the thumbnail", "Write description, tags and chapters"],
      publish: ["Upload and schedule", "Check it is live and the links work"],
      review: ["Post the Shorts and socials", "Check results at 48 hours", "Check results at 7 days"]
    },
    short: {
      idea: ["Choose the hook"], script: ["Write the script"], prep: ["Fact check the script"],
      film: ["Film or generate the visuals"], edit: ["Edit with captions", "Approve the final"],
      package: ["Write title and hashtags"], publish: ["Post to YouTube", "Post to TikTok and Instagram"],
      review: ["Check results at 48 hours"]
    },
    quiz: {
      idea: ["Pick the theme and check no question repeats"], script: ["Write about 45 questions, easy to hard"],
      prep: ["Check every answer against a source", "Check the spelling"],
      film: ["Build the episode with host, voice and timer"],
      edit: ["Check the timing and pictures all the way through", "Listen to the sound", "Approve the final"],
      package: ["Choose the title", "Make the thumbnail", "Write description and tags"],
      publish: ["Upload as made for kids and schedule", "Check it is live"],
      review: ["Check results at 48 hours", "Check results at 7 days"]
    },
    setup: {
      idea: ["Decide the channel name and check trade marks"],
      film: ["Finish the host character and voice"],
      package: ["Make the channel icon and banner", "Write the channel description"],
      publish: ["Create the YouTube channel", "Choose the audience setting", "Set the upload schedule"],
      review: ["Check progress towards monetisation"]
    },
    blank: {}
  };

  var TYPES = [["video", "Full video"], ["short", "Short"], ["quiz", "Kids' quiz"], ["setup", "Channel setup"], ["blank", "Start empty"]];

  var S = { token: "", projects: [], settings: null, view: "active", open: null, video: null };

  // ---------- small helpers ----------
  function id() { return (Date.now().toString(36) + Math.random().toString(36).slice(2, 8)); }
  function h(tag, props) {
    var el = document.createElement(tag), k;
    for (k in props || {}) {
      var v = props[k];
      if (v == null || v === false) continue;
      if (k.slice(0, 2) === "on") el.addEventListener(k.slice(2), v);
      else if (k === "class") el.className = v;
      else if (k === "style") el.style.cssText = v;
      else if (k === "value" || k === "checked" || k === "disabled" || k === "selected") el[k] = v;
      else el.setAttribute(k, v === true ? "" : v);
    }
    for (var i = 2; i < arguments.length; i++) [].concat(arguments[i]).forEach(function (c) {
      if (c != null && c !== false) el.append(c);
    });
    return el;
  }
  function ymd(d) { return d.getFullYear() + "-" + ("0" + (d.getMonth() + 1)).slice(-2) + "-" + ("0" + d.getDate()).slice(-2); }
  function today() { return ymd(new Date()); }
  function addDays(s, n) { var a = s.split("-"); return ymd(new Date(+a[0], a[1] - 1, +a[2] + n)); }
  function when(s) {
    var t = today();
    if (s === t) return "today";
    if (s === addDays(t, 1)) return "tomorrow";
    var a = s.split("-");
    return new Date(+a[0], a[1] - 1, +a[2]).toLocaleDateString("en-AU", { weekday: "short", day: "numeric", month: "short", year: a[0] === t.slice(0, 4) ? undefined : "numeric" });
  }
  function tone(s) { return s < today() ? "late" : s <= addDays(today(), 2) ? "soon" : "muted"; }
  function dueLabel(s, word) { return h("span", { class: tone(s) }, s < today() ? word + " was " + when(s) : word + " " + when(s)); }
  var toastTimer;
  function toast(msg, stay) {
    var el = document.getElementById("toast"); el.textContent = msg;
    clearTimeout(toastTimer); if (!stay) toastTimer = setTimeout(function () { el.textContent = ""; }, 3500);
  }
  function store(k, v) { try { if (v === undefined) return JSON.parse(localStorage.getItem(KEY + k)); if (v === null) localStorage.removeItem(KEY + k); else localStorage.setItem(KEY + k, JSON.stringify(v)); } catch (e) { return null; } }

  // ---------- progress ----------
  function left(v) { return v.tasks.filter(function (t) { return !t.done; }); }
  function isDone(v) { return v.tasks.length > 0 && !left(v).length; }
  function doneCount(p) { return p.videos.filter(isDone).length; }
  function nextStep(p) {
    for (var i = 0; i < p.videos.length; i++) { var l = left(p.videos[i])[0]; if (l) return { v: p.videos[i], t: l }; }
    return null;
  }
  function pct(tasks) { return tasks.length ? Math.round(100 * tasks.filter(function (t) { return t.done; }).length / tasks.length) : 0; }
  function stageName(k) { for (var i = 0; i < STAGES.length; i++) if (STAGES[i][0] === k) return STAGES[i][1]; return ""; }
  function byStage(v) {
    return STAGES.map(function (s) { return { key: s[0], name: s[1], tasks: v.tasks.filter(function (t) { return t.stage === s[0]; }) }; })
      .filter(function (s) { return s.tasks.length; });
  }
  function track(parts, label, cls) {
    return h("div", { class: "track " + (cls || ""), role: "img", "aria-label": label }, parts.map(function (n) { return h("i", { style: "--p:" + n + "%" }); }));
  }
  function dueItems() {
    var limit = addDays(today(), 7), out = [];
    S.projects.forEach(function (p) {
      if (p.status === "finished") return;
      p.videos.forEach(function (v) {
        v.tasks.forEach(function (t) { if (!t.done && t.due && t.due <= limit) out.push({ due: t.due, p: p, v: v, t: t }); });
        if (v.due && v.due <= limit && left(v).some(function (t) { return t.stage === "publish"; })) out.push({ due: v.due, p: p, v: v });
      });
    });
    return out.sort(function (a, b) { return a.due < b.due ? -1 : a.due > b.due ? 1 : 0; });
  }

  // ---------- server ----------
  function api(body) {
    if (DEMO) return Promise.resolve({ ok: true, rev: ((body.project || {}).rev || 0) + 1, settings: body.settings, to: "you" });
    body.token = S.token;
    var text = JSON.stringify(body);
    return fetch(ENDPOINT, { method: "POST", headers: { "Content-Type": "text/plain;charset=utf-8" }, body: text, keepalive: text.length < 50000 })
      .then(function (r) { if (!r.ok) throw new Error("http"); return r.json(); })
      .then(function (r) {
        if (r.error === "signed_out") { S.token = ""; store("", null); store("-data", null); render(); }
        return r;
      });
  }
  // Edits show straight away and save in the background, one request at a time per project.
  var jobs = {};
  function save(p) {
    cache();
    var j = jobs[p.id] || (jobs[p.id] = {});
    if (j.busy) { j.again = true; return; }
    j.busy = true; j.failed = false;
    api({ action: "saveProject", project: p }).then(function (r) {
      j.busy = false;
      if (r.ok) {
        p.rev = r.rev; p.updated = r.updated; cache();
        if (j.again) { j.again = false; save(p); } else delete jobs[p.id];
        return;
      }
      delete jobs[p.id];
      if (r.error === "conflict") {
        S.projects = S.projects.map(function (x) { return x.id === p.id ? r.project : x; });
        cache(); render(); toast("Changed on another device, so the latest version is shown. Redo your last change.");
      } else if (r.error === "deleted") {
        S.projects = S.projects.filter(function (x) { return x.id !== p.id; }); S.open = null;
        cache(); render(); toast("That project was deleted on another device.");
      } else if (r.error !== "signed_out") toast(r.error === "too_big" ? "Not saved: this project is too long. Shorten the notes or split it." : "Not saved. Reload the page and try again.", true);
    }).catch(function () {
      j.busy = false; j.again = false; j.failed = true;
      toast("Not saved yet. Will retry when you're back online.", true);
    });
  }
  function retry() {
    Object.keys(jobs).forEach(function (k) {
      if (!jobs[k].failed) return;
      var p = S.projects.filter(function (x) { return x.id === k; })[0];
      if (p) { toast(""); save(p); }
    });
  }
  addEventListener("online", retry);
  setInterval(retry, 20000);
  addEventListener("beforeunload", function (e) { if (Object.keys(jobs).length) e.preventDefault(); });
  function cache() { if (!DEMO) store("-data", { projects: S.projects, settings: S.settings }); }
  function refresh() {
    if (DEMO || !S.token || Object.keys(jobs).length || document.querySelector("dialog")) return;
    api({ action: "load" }).then(function (r) {
      if (!r.ok || Object.keys(jobs).length || document.querySelector("dialog")) return;
      S.projects = r.projects; S.settings = r.settings; cache(); render();
    }).catch(function () { toast("Can't reach the server. Showing the last saved copy."); });
  }
  document.addEventListener("visibilitychange", function () { if (!document.hidden) refresh(); });

  // ---------- screens ----------
  function render() {
    var app = document.getElementById("app"), y = scrollY, p = S.projects.filter(function (x) { return x.id === S.open; })[0];
    if (S.open && !p) S.open = null;
    app.replaceChildren(!DEMO && !LIVE ? notReady() : !DEMO && !S.token ? login() : p ? projectView(p) : home());
    scrollTo(0, y);
  }
  function go(pid, vid) { S.open = pid; S.video = vid || null; history.pushState({ p: pid, v: vid }, "", location.pathname + location.search + (pid ? "#" + pid : "")); render(); scrollTo(0, 0); }
  addEventListener("popstate", function () { S.open = location.hash.slice(1) || null; S.video = null; render(); });

  function notReady() {
    return h("main", { class: "wrap login" }, h("h1", {}, "AI MegaVault Projects"),
      h("p", { class: "muted" }, "The page is live. It still needs to be connected to its Google script before projects can be saved."),
      h("a", { href: "?demo" }, "Look around the demo"));
  }
  function login() {
    var err = h("p", { class: "err", role: "alert" }), btn = h("button", { class: "btn main" }, "Unlock");
    var pw = h("input", { type: "password", name: "password", autocomplete: "current-password", required: true });
    return h("main", { class: "wrap login" }, h("h1", {}, "AI MegaVault Projects"),
      h("form", { onsubmit: function (e) {
        e.preventDefault(); btn.disabled = true; btn.textContent = "Unlocking…"; err.textContent = "";
        api({ action: "login", password: pw.value }).then(function (r) {
          if (r.ok) { S.token = r.token; S.projects = r.projects; S.settings = r.settings; store("", r.token); cache(); render(); return; }
          err.textContent = r.error === "too_many_tries" ? "Too many wrong tries. Wait 15 minutes, then try again." : r.error === "not_configured" ? "Run setup in the Google script first." : "That password isn't right.";
          btn.disabled = false; btn.textContent = "Unlock";
        }).catch(function () { err.textContent = "Can't reach the server. Check your connection and try again."; btn.disabled = false; btn.textContent = "Unlock"; });
      } }, field("Password", pw), err, btn));
  }

  function home() {
    var list = S.projects.filter(function (p) { return (p.status === "finished") === (S.view === "finished"); });
    list.sort(function (a, b) { return (b.updated || "") < (a.updated || "") ? -1 : 1; });
    var due = dueItems(), nA = S.projects.filter(function (p) { return p.status !== "finished"; }).length;
    function tab(v, label) { return h("button", { "aria-pressed": String(S.view === v), onclick: function () { S.view = v; render(); } }, label); }
    return h("main", { class: "wrap" },
      DEMO && h("p", { class: "demo" }, "Demo with sample projects. Nothing here is saved."),
      h("header", { class: "top row between" }, h("h1", {}, "AI MegaVault Projects"),
        h("div", { class: "row" }, h("button", { class: "btn", onclick: settingsDialog }, "Settings"), h("button", { class: "btn main", onclick: newDialog }, "New project"))),
      due.length > 0 && h("section", { class: "due" }, h("h2", {}, "Due this week"), h("ul", {}, due.map(function (d) {
        return h("li", { class: "task" },
          d.t ? h("label", {}, checkbox(d.p, d.t), h("span", { class: "t" }, d.t.text, h("small", {}, dueLabel(d.due, "Due"), h("span", { class: "muted" }, ", " + place(d.p, d.v)))))
              : h("label", { style: "cursor:default" }, h("span", { class: "t" }, "Publish " + place(d.p, d.v), h("small", {}, dueLabel(d.due, "Goes out")))),
          h("button", { class: "more", "aria-label": "Open " + place(d.p, d.v), onclick: function () { go(d.p.id, d.v.id); } }, "Open"));
      }))),
      h("div", { class: "tabs" }, tab("active", "In progress (" + nA + ")"), tab("finished", "Finished (" + (S.projects.length - nA) + ")")),
      list.length ? h("div", { class: "cards" }, list.map(card)) : h("p", { class: "empty" }, S.view === "finished" ? "Projects you finish will appear here." : "No projects yet. Start one with New project."));
  }
  function place(p, v) { return p.videos.length > 1 ? p.title + ", " + v.title : p.title; }
  function card(p) {
    var n = nextStep(p), series = p.videos.length > 1, d = doneCount(p);
    var bars = series ? p.videos.map(function (v) { return pct(v.tasks); }) : byStage(p.videos[0]).map(function (s) { return pct(s.tasks); });
    var all = [].concat.apply([], p.videos.map(function (v) { return v.tasks; }));
    return h("button", { class: "card", onclick: function () { go(p.id); } },
      h("div", { class: "row between" }, h("h2", {}, p.title), h("span", { class: "count" }, series ? d + "/" + p.videos.length + " videos" : pct(all) + "%")),
      track(bars, pct(all) + "% of steps done"),
      p.status !== "finished" && h("p", { class: "next small" }, n ? [h("span", { class: "muted" }, "Next: "), (series ? n.v.title + ": " : "") + n.t.text] : "Every step is ticked. Ready to finish."),
      p.status === "finished" && p.finishedAt && h("p", { class: "next small muted" }, "Finished " + when(p.finishedAt)));
  }

  function checkbox(p, t) {
    return h("input", { type: "checkbox", checked: !!t.done, "data-id": t.id, onchange: function () {
      t.done = this.checked ? today() : ""; save(p); render();
      var again = document.querySelector('[data-id="' + t.id + '"]'); if (again) again.focus({ preventScroll: true });
      if (t.done && !nextStep(p)) toast("Every step is done. You can finish this project.");
    } });
  }

  function projectView(p) {
    var series = p.videos.length > 1, fin = p.status === "finished", n = nextStep(p);
    if (S.video === null) S.video = n ? n.v.id : p.videos.length === 1 ? p.videos[0].id : "";
    return h("main", { class: "wrap" },
      h("div", { class: "row between" }, h("button", { class: "link", onclick: function () { go(null); } }, "All projects"),
        h("button", { class: "link", onclick: function () { projectDialog(p); } }, "Edit project")),
      h("h1", {}, p.title),
      h("p", { class: "meta muted" }, (series ? doneCount(p) + " of " + p.videos.length + " videos done" : "Single video") + (fin ? ", finished" : "") + (p.mute ? ", reminders off" : "")),
      p.notes && h("p", { class: "notes" }, p.notes),
      p.videos.map(function (v) { return videoView(p, v); }),
      h("div", { class: "foot row between" },
        h("button", { class: "btn", onclick: function () { videoDialog(p, null); } }, "Add a video"),
        fin ? h("button", { class: "btn main", onclick: function () { p.status = S.view = "active"; p.finishedAt = ""; save(p); render(); toast("Project reopened."); } }, "Reopen project")
            : h("button", { class: "btn main", onclick: function () { finish(p); } }, "Finish project")));
  }
  function finish(p) {
    var open = p.videos.reduce(function (n, v) { return n + left(v).length; }, 0);
    function go2() { p.status = "finished"; p.finishedAt = today(); save(p); S.view = "active"; go(null); toast("Finished: " + p.title); }
    if (!open) return go2();
    confirmDialog("Finish with " + open + (open === 1 ? " step" : " steps") + " still open?", "The open steps stay unticked. You can reopen the project later.", "Finish project", go2);
  }
  function videoView(p, v) {
    var stages = byStage(v), open = S.video === v.id, now = left(v)[0];
    return h("section", { class: "video" },
      h("button", { "aria-expanded": String(open), onclick: function () { S.video = open ? "" : v.id; render(); } },
        h("div", { class: "row between" }, h("h2", {}, v.title), h("span", { class: "small muted" }, isDone(v) ? "Done" : now ? stageName(now.stage) : "No steps yet")),
        stages.length > 0 && track(stages.map(function (s) { return pct(s.tasks); }), pct(v.tasks) + "% of steps done", "part")),
      open && h("div", { class: "body" },
        h("div", { class: "row small" },
          v.due ? dueLabel(v.due, "Publish date") : h("span", { class: "muted" }, "No publish date"),
          v.link && /^https?:\/\//i.test(v.link) && h("a", { href: v.link, target: "_blank", rel: "noopener" }, "Open link"),
          h("button", { class: "link", onclick: function () { videoDialog(p, v); } }, "Edit video")),
        v.notes && h("p", { class: "notes small muted" }, v.notes),
        stages.map(function (s) {
          return h("div", { class: "stage" },
            h("div", { class: "row between" }, h("h3", {}, s.name), s.key === "prep" && left({ tasks: s.tasks }).length > 0 && h("button", { class: "link small", onclick: function () { copyPrep(p, v); } }, "Copy prep request for Claude")),
            h("ul", {}, s.tasks.map(function (t) {
              return h("li", { class: "task" }, h("label", {}, checkbox(p, t), h("span", { class: "t" }, t.text, t.due && !t.done && h("small", {}, dueLabel(t.due, "Due")))),
                h("button", { class: "more", "aria-label": "Edit step: " + t.text, onclick: function () { taskDialog(p, v, t); } }, "Edit"));
            })));
        }),
        h("button", { class: "btn", style: "margin-top:1.1rem", onclick: function () { taskDialog(p, v, null); } }, "Add a step")));
  }
  function copyPrep(p, v) {
    navigator.clipboard.writeText("prep\n\nVideo: " + place(p, v) + (v.due ? "\nPublish date: " + v.due : "") + "\n\nScript:\n")
      .then(function () { toast("Copied. Paste it into Claude, then add your script."); }, function () { toast("Couldn't copy. Type \"prep\" in Claude with your script."); });
  }

  // ---------- dialogs ----------
  function field(label, input, hint) { return h("label", { class: "field" }, h("span", {}, label), input, hint && h("small", {}, hint)); }
  function select(opts, val) { return h("select", {}, opts.map(function (o) { return h("option", { value: o[0], selected: String(o[0]) === String(val) }, o[1]); })); }
  function dialog(title, body, action, onOk, extra) {
    var err = h("p", { class: "err", role: "alert" });
    var d = h("dialog", { "aria-label": title, onclose: function () { d.remove(); } },
      h("form", { onsubmit: function (e) { e.preventDefault(); var m = onOk(err, d); if (typeof m === "string") err.textContent = m; else if (m !== false) d.close(); } },
        h("h2", {}, title), body, err,
        h("div", { class: "row between" }, h("div", { class: "row" }, extra ? extra({ close: function () { d.close(); } }) : null),
          h("div", { class: "row" }, h("button", { type: "button", class: "btn", onclick: function () { d.close(); } }, "Cancel"), h("button", { class: "btn main" }, action)))));
    document.body.append(d); d.showModal();
    return d;
  }
  function confirmDialog(title, text, action, fn) { dialog(title, h("p", { class: "muted" }, text), action, function () { fn(); }); }
  function removeBtn(label, title, text, fn) {
    return function (d) { return h("button", { type: "button", class: "btn danger", onclick: function () { d.close(); confirmDialog(title, text, label, fn); } }, label); };
  }

  function makeVideo(title, type, due) {
    var tasks = [];
    STAGES.forEach(function (s) { (STEPS[type][s[0]] || []).forEach(function (x) { tasks.push({ id: id(), stage: s[0], text: x, done: "", due: "" }); }); });
    return { id: id(), title: title, due: due || "", link: "", notes: "", tasks: tasks };
  }
  function newDialog() {
    var name = h("input", { required: true, maxlength: 120, placeholder: "e.g. Suno beginner series" });
    var count = h("input", { type: "number", min: 1, max: 20, value: 1, inputmode: "numeric", required: true });
    var type = select(TYPES, "video");
    var first = h("input", { type: "date" }), gap = select([[7, "Every week"], [14, "Every 2 weeks"], [3, "Every 3 days"], [1, "Every day"]], 7);
    var notes = h("textarea", { maxlength: 4000 }), gapField = field("Then publish", gap);
    function sync() { gapField.style.display = +count.value > 1 ? "" : "none"; } count.oninput = sync; sync();
    dialog("New project", [field("Project name", name), h("div", { class: "two" }, field("How many videos?", count), field("Checklist", type)),
      h("div", { class: "two" }, field("First publish date", first, "Optional"), gapField), field("Notes", notes, "Optional")], "Create project", function () {
      if (!name.value.trim()) return "Give the project a name.";
      var n = Math.max(1, Math.min(20, +count.value || 1)), vids = [];
      for (var i = 0; i < n; i++) vids.push(makeVideo(n > 1 ? "Part " + (i + 1) : name.value.trim(), type.value, first.value ? addDays(first.value, i * gap.value) : ""));
      var p = { id: id(), rev: 0, title: name.value.trim(), status: "active", notes: notes.value.trim(), mute: false, created: today(), finishedAt: "", videos: vids };
      S.projects.push(p); save(p); go(p.id);
    });
  }
  function projectDialog(p) {
    var name = h("input", { value: p.title, required: true, maxlength: 120 }), notes = h("textarea", { value: p.notes || "", maxlength: 4000 });
    var mute = h("input", { type: "checkbox", checked: !p.mute }), first = h("input", { type: "date", value: "" }), gap = select([["", "Leave dates as they are"], [7, "Every week"], [14, "Every 2 weeks"], [3, "Every 3 days"], [1, "Every day"]], "");
    dialog("Edit project", [field("Project name", name), field("Notes", notes),
      p.videos.length > 1 && h("div", { class: "two" }, field("Set publish dates from", first), field("Then publish", gap)),
      h("label", { class: "check" }, mute, "Include in email reminders")], "Save", function () {
      if (!name.value.trim()) return "Give the project a name.";
      if (!!first.value !== !!gap.value) return "To set publish dates, choose both a start date and how often.";
      p.title = name.value.trim(); p.notes = notes.value.trim(); p.mute = !mute.checked;
      if (first.value) p.videos.forEach(function (v, i) { v.due = addDays(first.value, i * gap.value); });
      save(p); render();
    }, removeBtn("Delete project", "Delete " + p.title + "?", "This removes the project and its checklist for good.", function () {
      function drop() { S.projects = S.projects.filter(function (x) { return x !== p; }); delete jobs[p.id]; cache(); go(null); toast("Project deleted."); }
      api({ action: "deleteProject", id: p.id }).then(function (r) { if (r.ok) drop(); else toast("Couldn't delete it. Try again."); }).catch(function () { toast("Couldn't delete it. Check your connection."); });
    }));
  }
  function videoDialog(p, v) {
    var name = h("input", { value: v ? v.title : "", required: true, maxlength: 140 }), due = h("input", { type: "date", value: v ? v.due : "" });
    var link = h("input", { type: "url", value: v ? v.link : "", placeholder: "https://" }), notes = h("textarea", { value: v ? v.notes : "", maxlength: 3000 });
    var type = select(TYPES, "video");
    dialog(v ? "Edit video" : "Add a video", [field("Video title", name), h("div", { class: "two" }, field("Publish date", due), !v && field("Checklist", type)),
      v && field("Link", link, "Script, Drive folder or YouTube link"), field("Notes", notes)], v ? "Save" : "Add video", function () {
      if (!name.value.trim()) return "Give the video a title.";
      var x = v || makeVideo("", type.value); x.title = name.value.trim(); x.due = due.value; x.link = link.value.trim(); x.notes = notes.value.trim();
      if (!v) { p.videos.push(x); S.video = x.id; }
      save(p); render();
    }, v && p.videos.length > 1 && removeBtn("Remove video", "Remove " + v.title + "?", "This removes the video and its checklist from the project.", function () {
      p.videos = p.videos.filter(function (x) { return x !== v; }); S.video = ""; save(p); render();
    }));
  }
  function taskDialog(p, v, t) {
    var cur = left(v)[0], text = h("input", { value: t ? t.text : "", required: true, maxlength: 200 }), due = h("input", { type: "date", value: t ? t.due : "" });
    var stage = select(STAGES, t ? t.stage : cur ? cur.stage : "idea");
    dialog(t ? "Edit step" : "Add a step", [field("Step", text), h("div", { class: "two" }, field("Stage", stage), field("Due date", due, "You'll get an email reminder"))], t ? "Save" : "Add step", function () {
      if (!text.value.trim()) return "Describe the step.";
      var x = t || { id: id(), done: "" }; x.text = text.value.trim(); x.due = due.value;
      if (!t || x.stage !== stage.value) { // keep tasks in stage order, so "next step" is right
        x.stage = stage.value; v.tasks = v.tasks.filter(function (y) { return y !== x; }).concat(x);
        var order = STAGES.map(function (s) { return s[0]; });
        v.tasks = v.tasks.map(function (y, i) { return [order.indexOf(y.stage), i, y]; }).sort(function (a, b) { return a[0] - b[0] || a[1] - b[1]; }).map(function (a) { return a[2]; });
      }
      save(p); render();
    }, t && function (d) { return h("button", { type: "button", class: "btn danger", onclick: function () { v.tasks = v.tasks.filter(function (y) { return y !== t; }); d.close(); save(p); render(); } }, "Remove step"); });
  }
  function settingsDialog() {
    var s = S.settings || {}, hours = []; for (var i = 5; i <= 21; i++) hours.push([i, (i % 12 || 12) + (i < 12 ? " am" : " pm")]);
    var email = h("input", { type: "email", value: s.emailTo || "", required: true });
    var mode = select([["due", "Only when something is due"], ["daily", "Every weekday"], ["off", "Off"]], s.mode), hour = select(hours, s.hour);
    var lead = select([[0, "On the day"], [1, "1 day before"], [2, "2 days before"], [3, "3 days before"], [7, "A week before"]], s.leadDays);
    var cur = h("input", { type: "password", autocomplete: "current-password" }), next = h("input", { type: "password", autocomplete: "new-password", minlength: 8 });
    var send = h("button", { type: "button", class: "btn", onclick: function () {
      send.disabled = true; api({ action: "sendNow" }).then(function (r) { toast(r.ok ? "Sent to " + r.to + "." : "Couldn't send it. Try again."); }).catch(function () { toast("Couldn't send it. Check your connection."); }).then(function () { send.disabled = false; });
    } }, "Email me my list now");
    dialog("Settings", [field("Send reminders to", email), h("div", { class: "two" }, field("How often", mode), field("From", hour, "Brisbane time, weekdays")), field("Start reminding me", lead), h("div", {}, send),
      h("div", { class: "two" }, field("Current password", cur, "Only to change it"), field("New password", next, "8 characters or more"))], "Save", function (err, d) {
      if (next.value && next.value.length < 8) return "The new password needs at least 8 characters.";
      api({ action: "saveSettings", settings: { emailTo: email.value.trim(), mode: mode.value, hour: +hour.value, leadDays: +lead.value } }).then(function (r) {
        if (!r.ok) { err.textContent = r.error === "bad_email" ? "Check the email address." : "Couldn't save. Try again."; return; }
        S.settings = r.settings; cache();
        if (!next.value) { d.close(); toast("Settings saved."); return; }
        return api({ action: "changePassword", current: cur.value, next: next.value }).then(function (r2) {
          if (!r2.ok) { err.textContent = "The current password isn't right."; return; }
          if (r2.token) { S.token = r2.token; store("", r2.token); } d.close(); toast("Password changed. Other devices are signed out.");
        });
      }).catch(function () { err.textContent = "Couldn't save. Check your connection."; });
      return false;
    }, function (d) { return h("button", { type: "button", class: "btn", onclick: function () { d.close(); S.token = ""; S.projects = []; store("", null); store("-data", null); if (DEMO) location.href = location.pathname; else render(); } }, "Lock"); });
  }

  // ---------- start ----------
  function demo() {
    function tick(v, n, d) { v.tasks.slice(0, n).forEach(function (t) { t.done = today(); }); if (d && v.tasks[n]) v.tasks[n].due = d; return v; }
    S.settings = { emailTo: "you@example.com", mode: "due", hour: 8, leadDays: 2 };
    S.projects = [
      { id: "demo1", rev: 1, title: "Sample four-part series", status: "active", notes: "", updated: "3", videos: [tick(makeVideo("Part 1: Setup", "video", addDays(today(), 5)), 8, addDays(today(), 1)), tick(makeVideo("Part 2: Build", "video", addDays(today(), 12)), 1), makeVideo("Part 3: Put it together", "video", addDays(today(), 19)), makeVideo("Part 4: Final edit", "video", addDays(today(), 26))] },
      { id: "demo2", rev: 1, title: "Sample single video", status: "active", notes: "", updated: "2", videos: [tick(makeVideo("Sample single video", "video"), 12)] },
      { id: "demo3", rev: 1, title: "Sample Short", status: "finished", finishedAt: addDays(today(), -4), notes: "", updated: "1", videos: [tick(makeVideo("Sample Short", "short"), 99)] }];
  }
  S.open = location.hash.slice(1) || null;
  if (DEMO) demo();
  else if (LIVE) {
    S.token = store("") || "";
    var c = S.token && store("-data"); if (c) { S.projects = c.projects; S.settings = c.settings; }
  }
  render(); if (LIVE) refresh();
})();
