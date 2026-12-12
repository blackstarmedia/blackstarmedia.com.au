#!/usr/bin/env python3
"""Pirates gallery: process newly uploaded photos end to end.

Every step reads/writes files in a work directory (WORK, default ./pirates-run) so a
step can be re-run on its own. Run the steps in this order (SKILL.md explains each):

  pending   ask the gallery API what's new           -> pending.json   (exit 3 = nothing new,
                                                                         exit 4 = upload still going)
  exif      capture time of each loose photo          -> exif.json
  plan      split loose photos into games by time     -> plan.json
  organise  create game folders + move loose photos   (uses plan.json)
  download  new photos + a reference sample per player -> photos/, refs.txt
  faces     detect faces + 128-d embeddings           -> faces.json, faces_emb.npy, crops/
  refs      one face reference per player             -> refs.npz, refs_report.json
  blur      sharpness of every new photo              -> blur.json, blurry.json
  match     tag players in the sharp new photos       -> tags_new.json
  review    one numbered contact sheet per player     -> review/<Name>.jpg, review/index.json
  apply     add tags, park blurry photos, mark processed
  verify    re-read the gallery and summarise         -> summary.json
  top5      each player's Top 5 action shots (face + ball); --apply saves, --new for scheduled runs
  results   final score + top scorer for one game (from the owner's scorecard screenshot)
  stats     final score, top scorer and Pirates box score for any number of games (from a JSON file)
  clean     delete photos, faces, crops and embeddings (always run at the end)

Needs env PIRATES_PASSWORD and PIRATES_TAG_PASSWORD (gallery + tagging passwords).
Models are fetched by setup.sh into $WORK/models.
"""
import io, json, os, re, ssl, sys, time, glob, shutil, urllib.request, concurrent.futures as cf
from collections import defaultdict
from datetime import datetime, timezone

ENDPOINT = ("https://script.google.com/macros/s/AKfycbx-b68-wSrHyN012E1G2BOW2dFMkjO7XmZYEuMv42Df_9HC_"
            "DpcDgMEX7Q1uaaCNhcsyQ/exec")
BLURRY_FOLDER_ID = "1Ku_n9FsWllfm6kZsHe2Av7AMTvc91bPG"

# Tuned on the first 7 games (see SKILL.md before changing).
RADIUS, MARGIN = 0.40, 0.05     # face distance to a player's reference / lead over the runner-up
MIN_AREA = 0.12                 # player's body box must cover >= 12% of the photo (owner: 30 -> 20 -> 15 -> 12%)
MIN_FACE = 40                   # px; smaller faces are crowd/background
SOFT = 0.46                     # weaker face match: accepted only when her jersey number agrees
NUM_OK, NUM_ONLY = 0.60, 0.70   # OCR confidence to use a jersey number / to tag on the number alone
COLOUR_MAX = 60                 # number-only tags: torso colour within this RGB distance of the game's Pirates kit
BLUR_MIN = 260                  # sharpness below this = blurry -> review folder
SETTLE_MIN = 20                 # newest upload must be this many minutes old (upload finished)
REFS_PER_PLAYER = 30            # tagged photos per player used to build her reference
GAME_GAP_MIN = 25               # a gap this long between shots starts a new game
GAME_MAX_MIN = 80               # ...as does any 8+ min gap once a game has run this long
SMALL_GAME = 40                 # clusters smaller than this merge into the nearest game
BURST_SEC = 2.0                 # owner: frames shot within 2 s of each other = one burst of the same action

W = os.path.abspath(os.environ.get("WORK", "pirates-run"))
CTX = ssl.create_default_context(cafile="/root/.ccr/ca-bundle.crt") if os.path.exists(
    "/root/.ccr/ca-bundle.crt") else ssl.create_default_context()
UA = {"User-Agent": "Mozilla/5.0"}


def p(*a):
    return os.path.join(W, *a)


def load(name):
    with open(p(name)) as f:
        return json.load(f)


def save(name, obj):
    with open(p(name), "w") as f:
        json.dump(obj, f, indent=1, default=float)


# ---------------------------------------------------------------- gallery API

def api(action=None, **body):
    body["password"] = os.environ["PIRATES_PASSWORD"]
    if action:
        body["action"] = action
        body["tagPassword"] = os.environ["PIRATES_TAG_PASSWORD"]
    data = json.dumps(body).encode()
    for attempt in range(4):
        try:
            req = urllib.request.Request(ENDPOINT, data=data, headers={"Content-Type": "text/plain", **UA})
            out = json.loads(urllib.request.urlopen(req, context=CTX, timeout=360).read())
            if not out.get("ok"):
                raise SystemExit(f"API {action or 'list'} failed: {out}")
            return out
        except (OSError, ValueError) as e:
            if attempt == 3:
                raise
            time.sleep(5 * (attempt + 1))


NO_PLAYER = "No player"          # owner's marker (gallery Untagged view): checked, no Pirates player in it


def listing():
    d = api()
    d["roster"] = [n for n in d.get("roster", []) if n != NO_PLAYER]
    for a in d.get("albums", []):
        for it in a.get("items", []):
            if NO_PLAYER in it.get("players", []):
                it["players"] = [n for n in it["players"] if n != NO_PLAYER]
    save("albums.json", d)
    return d


def fetch(fid, rng=None, timeout=90):
    url = f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t"
    h = dict(UA)
    if rng:
        h["Range"] = rng
    for attempt in range(3):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers=h), context=CTX,
                                          timeout=timeout).read()
        except Exception:
            time.sleep(2 * (attempt + 1))
    return None


def images(files):
    return [f for f in files if f["mime"].startswith("image/")]


# ---------------------------------------------------------------- 1. pending

def cmd_pending():
    d = api("pending")
    if "loose" not in d:
        raise SystemExit("The gallery's Apps Script is out of date (no 'pending' action). Paste "
                         "scripts/pirates-gallery.gs into Apps Script and deploy a new version.")
    save("pending.json", d)
    loose, inf = d["loose"], d["inFolders"]
    print(f"since={d['since']} loose={len(loose)} new-in-game-folders={len(inf)}")
    for name in sorted({f['folderName'] for f in inf}):
        print(f"  {name}: {sum(f['folderName'] == name for f in inf)} new")
    allf = loose + inf
    if not d["since"]:
        r = api("markProcessed", until=d["now"])          # first run: start watching from now
        print("Started watching game folders from", r["since"])
    if not allf:
        print("Nothing new.")
        sys.exit(3)
    newest = max(datetime.fromisoformat(f["created"].replace("Z", "+00:00")) for f in allf)
    age = (datetime.now(timezone.utc) - newest).total_seconds() / 60
    if age < SETTLE_MIN:
        print(f"Newest upload is {age:.0f} min old - upload probably still running; try next run.")
        sys.exit(4)
    print(f"{len(images(allf))} new photos to process (newest upload {age:.0f} min ago).")


# ---------------------------------------------------------------- 2. exif

def exif_time(f):
    from PIL import Image
    data = fetch(f["id"], "bytes=0-131071", 40)
    try:
        ex = Image.open(io.BytesIO(data)).getexif()
        sub = ex.get_ifd(0x8769)
        t = sub.get(36867) or sub.get(36868) or ex.get(306)
        ss = str(sub.get(37521) or sub.get(37522) or "").strip()          # sub-seconds, for bursts
        return dict(f, time=str(t).strip() if t else None, sub=ss if ss.isdigit() else "")
    except Exception:
        return dict(f, time=None)


def shot_seconds(o):
    """Capture time in seconds (with sub-seconds when the camera writes them), or None."""
    try:
        t = datetime.strptime(o["time"][:19], "%Y:%m:%d %H:%M:%S").timestamp()
    except Exception:
        return None
    return t + (float("0." + o["sub"]) if o.get("sub") else 0.0)


def capture_times(pids):
    """{photo id: seconds} for these photos; EXIF is read once and cached in times.json."""
    have = load("times.json") if os.path.exists(p("times.json")) else {}
    todo = [{"id": x} for x in pids if x not in have]
    with cf.ThreadPoolExecutor(16) as ex:
        for o in ex.map(exif_time, todo):
            have[o["id"]] = shot_seconds(o)
    save("times.json", have)
    return {x: have[x] for x in pids if have.get(x) is not None}


def bursts(times):
    """Runs of consecutive frames all within BURST_SEC of the run's first frame (2+ frames)."""
    out, cur = [], []
    for pid, t in sorted(times.items(), key=lambda kv: kv[1]):
        if cur and t - times[cur[0]] <= BURST_SEC:
            cur.append(pid)
        else:
            if len(cur) > 1:
                out.append(cur)
            cur = [pid]
    if len(cur) > 1:
        out.append(cur)
    return out


def cmd_exif():
    loose = images(load("pending.json")["loose"])
    with cf.ThreadPoolExecutor(16) as ex:
        out = list(ex.map(exif_time, loose))
    save("exif.json", out)
    print(f"loose photos {len(out)}, with capture time {sum(1 for o in out if o['time'])}")


# ---------------------------------------------------------------- 3. plan

def num(name):
    m = re.findall(r"\d+", name)
    return int(m[-1]) if m else 0


def split_games(rows):
    """rows: [(datetime, item)] sorted. Returns a list of games (lists of items)."""
    games, start, prev = [], None, None
    for t, it in rows:
        gap = (t - prev).total_seconds() / 60 if prev else 0
        if prev is None or gap > GAME_GAP_MIN or ((t - start).total_seconds() / 60 > GAME_MAX_MIN and gap > 8):
            games.append([]); start = t
        games[-1].append((t, it)); prev = t
    # merge tiny clusters (warm-up, a stray shot) into the closest neighbour in time
    changed = True
    while changed and len(games) > 1:
        changed = False
        for k, g in enumerate(games):
            if len(g) >= SMALL_GAME:
                continue
            before = (g[0][0] - games[k - 1][-1][0]).total_seconds() if k > 0 else 1e12
            after = (games[k + 1][0][0] - g[-1][0]).total_seconds() if k + 1 < len(games) else 1e12
            j = k - 1 if before <= after else k + 1
            games[j] = sorted(games[j] + g, key=lambda r: r[0])
            del games[k]; changed = True
            break
    return [[it for _, it in g] for g in games]


def by_fixture(date, games, fixtures):
    """Match each time-cluster to the fixture with the nearest tip-off (clusters that land on the
    same fixture are merged). Returns (games, folder names) in fixture order."""
    tip = [datetime.strptime(f"{date} {f['time']}", "%Y-%m-%d %H:%M") for f in fixtures]
    groups = defaultdict(list)
    for g in games:
        t0 = min(datetime.strptime(o["time"][:19], "%Y:%m:%d %H:%M:%S") for o in g)
        k = min(range(len(tip)), key=lambda i: abs((t0 - tip[i]).total_seconds()))
        groups[k] += g
    out_games, names = [], []
    for k in sorted(groups):
        out_games.append(sorted(groups[k], key=lambda o: o["time"]))
        names.append(f"{date} Game {k + 1} v {fixtures[k]['short']}")
    return out_games, names


def cmd_plan():
    pend = load("pending.json"); ex = load("exif.json")
    timed = sorted(((datetime.strptime(o["time"][:19], "%Y:%m:%d %H:%M:%S"), o) for o in ex if o["time"]),
                   key=lambda r: r[0])
    by_date = defaultdict(list)
    for t, o in timed:
        by_date[t.strftime("%Y-%m-%d")].append((t, o))
    folders = pend["folders"]
    sched = defaultdict(list)
    sp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "schedule.json")
    if os.path.exists(sp):
        for s in json.load(open(sp))["games"]:
            sched[s["date"]].append(s)
    plan = {"createFolders": [], "moves": [], "games": [], "untimed": []}
    for date in sorted(by_date):
        games = split_games(by_date[date])
        fixtures = sorted(sched.get(date, []), key=lambda s: s["time"])
        if fixtures:
            games, names = by_fixture(date, games, fixtures)
        else:
            names = [None] * len(games)
        # existing folders for this date, in game order: empty ones are waiting for these photos
        existing = sorted([f for f in folders if f["name"].startswith(date)], key=lambda f: f["name"])
        waiting = [f for f in existing if f["empty"]]
        used = len(existing)
        for k, g in enumerate(games):
            if names[k]:
                # fixture known: reuse a folder already named for this opponent, else create it
                opp = names[k].split(" v ", 1)[1].lower()
                same = [f for f in existing if f["name"] == names[k] or f["name"].lower().endswith(" v " + opp)]
                if same:
                    dest = {"id": same[0]["id"], "name": same[0]["name"]}
                elif names[k] in plan["createFolders"]:
                    dest = {"id": None, "name": names[k]}
                else:
                    plan["createFolders"].append(names[k]); dest = {"id": None, "name": names[k]}
            elif k < len(waiting):
                dest = {"id": waiting[k]["id"], "name": waiting[k]["name"]}
            else:
                used += 1
                name = f"{date} Game {used}"
                while any(f["name"] == name for f in folders) or name in plan["createFolders"]:
                    used += 1; name = f"{date} Game {used}"
                plan["createFolders"].append(name)
                dest = {"id": None, "name": name}
            ts = [datetime.strptime(o["time"][:19], "%Y:%m:%d %H:%M:%S") for o in g]
            plan["games"].append({"folder": dest["name"], "new_folder": dest["id"] is None, "photos": len(g),
                                  "first": min(ts).strftime("%H:%M"), "last": max(ts).strftime("%H:%M"),
                                  "files": f"{g[0]['name']} .. {g[-1]['name']}"})
            plan["moves"] += [{"id": o["id"], "folder": dest["name"], "folderId": dest["id"]} for o in g]
    # no capture time: follow the timed photo with the nearest file number
    placed = sorted(((num(m_name(ex, mv["id"])), mv) for mv in plan["moves"]), key=lambda r: r[0])
    for o in ex:
        if o["time"]:
            continue
        if placed:
            n = num(o["name"])
            near = min(placed, key=lambda r: abs(r[0] - n))[1]
            plan["moves"].append({"id": o["id"], "folder": near["folder"], "folderId": near["folderId"]})
        else:
            plan["untimed"].append(o["name"])
    save("plan.json", plan)
    for g in plan["games"]:
        print(f"{g['folder']:<34} {g['photos']:4d} photos  {g['first']}-{g['last']}  "
              f"{'NEW folder' if g['new_folder'] else 'existing folder'}  ({g['files']})")
    if plan["untimed"]:
        print("left in root (no capture time, nothing to place them by):", len(plan["untimed"]))


def m_name(ex, fid):
    return next(o["name"] for o in ex if o["id"] == fid)


# ---------------------------------------------------------------- 4. organise

def cmd_organise():
    plan = load("plan.json")
    ids = {}
    if plan["createFolders"]:
        ids = api("organise", createFolders=plan["createFolders"], moves=[])["folders"]
        print("folders:", ids)
    moves = [{"id": m["id"], "to": m["folderId"] or ids[m["folder"]]} for m in plan["moves"]]
    moved, failed = 0, []
    for i in range(0, len(moves), 150):
        batch = moves[i:i + 150]
        while batch:
            r = api("organise", moves=batch)
            moved += r["moved"]; failed += r["failed"]
            batch = batch[len(batch) - r["remaining"]:] if r["remaining"] else []
        print(f"moved {moved}/{len(moves)}")
    if failed:
        print("FAILED to move:", failed)


# ---------------------------------------------------------------- 5. download

def get_photo(fid):
    path = p("photos", fid + ".jpg")
    if os.path.exists(path) and os.path.getsize(path) > 10000:
        return True
    data = fetch(fid)
    if data and len(data) > 10000 and data[:2] == b"\xff\xd8":     # JPEG only (camera/phone default)
        with open(path, "wb") as f:
            f.write(data)
        return True
    return False


def cmd_download():
    os.makedirs(p("photos"), exist_ok=True)
    pend = load("pending.json") if os.path.exists(p("pending.json")) else {"loose": [], "inFolders": []}
    new = [f["id"] for f in images(pend["loose"] + pend["inFolders"])]
    d = listing()
    tagged = defaultdict(list)          # newest albums first, so references follow the current look
    for a in sorted(d["albums"], key=lambda a: a["date"] or "", reverse=True):
        for it in a["items"]:
            for n in it.get("players", []):
                if it["id"] not in new:
                    tagged[n].append(it["id"])
    refs = []
    for n in d["roster"]:
        ids = tagged[n]
        step = max(1, len(ids) // REFS_PER_PLAYER)
        refs += ids[::step][:REFS_PER_PLAYER]
    refs = sorted(set(refs))
    with open(p("new.txt"), "w") as f:
        f.write("\n".join(new))
    with open(p("refs.txt"), "w") as f:
        f.write("\n".join(refs))
    with cf.ThreadPoolExecutor(16) as ex:
        ok = list(ex.map(get_photo, new + refs))
    print(f"downloaded {sum(ok)} of {len(ok)} (new {len(new)}, reference {len(refs)})")


def ids_in(name):
    with open(p(name)) as f:
        return [l.strip() for l in f if l.strip()]


# ---------------------------------------------------------------- 6. faces

def _face_init():
    global det, sp, rec
    import dlib
    det = dlib.get_frontal_face_detector()
    sp = dlib.shape_predictor(p("models", "shape_predictor_5_face_landmarks.dat"))
    rec = dlib.face_recognition_model_v1(p("models", "dlib_face_recognition_resnet_model_v1.dat"))


def open_img(pid):
    from PIL import Image, ImageOps
    return ImageOps.exif_transpose(Image.open(p("photos", pid + ".jpg"))).convert("RGB")


def _faces(pid):
    import numpy as np
    try:
        img = open_img(pid)
    except Exception:
        return []
    im = np.array(img); out = []
    for k, r in enumerate(det(im, 1)):
        if r.width() < MIN_FACE:
            continue
        emb = np.array(rec.compute_face_descriptor(im, sp(im, r), 1), dtype=np.float32)
        pad = int(r.width() * 0.35)
        box = (max(0, r.left() - pad), max(0, r.top() - pad),
               min(img.width, r.right() + pad), min(img.height, r.bottom() + pad))
        crop = f"{pid}_{k}.jpg"
        img.crop(box).resize((120, 120)).save(p("crops", crop), quality=85)
        out.append(dict(photo=pid, crop=crop, size=r.width(),
                        box=[r.left(), r.top(), r.right(), r.bottom()], emb=emb.tolist()))
    return out


def cmd_faces():
    import numpy as np
    from multiprocessing import Pool
    os.makedirs(p("crops"), exist_ok=True)
    pids = [os.path.basename(f)[:-4] for f in sorted(glob.glob(p("photos", "*.jpg")))]
    if os.path.exists(p("refs.txt")):                 # faces here only build references; match scans new photos itself
        refs = set(ids_in("refs.txt")); pids = [x for x in pids if x in refs]
    with Pool(os.cpu_count() or 4, initializer=_face_init) as pool:
        res = [f for r in pool.imap_unordered(_faces, pids, chunksize=4) for f in r]
    np.save(p("faces_emb.npy"), np.array([r.pop("emb") for r in res], dtype=np.float32).reshape(-1, 128))
    save("faces.json", res)
    print("faces", len(res), "in", len({r['photo'] for r in res}), "of", len(pids), "photos")


# ---------------------------------------------------------------- 7. refs

def cmd_refs():
    import dlib, numpy as np
    d = load("albums.json"); faces = load("faces.json"); emb = np.load(p("faces_emb.npy"))
    refset = set(ids_in("refs.txt"))
    tags = defaultdict(set)
    for a in d["albums"]:
        for it in a["items"]:
            if it["id"] in refset:
                for n in it.get("players", []):
                    tags[n].add(it["id"])
    by_photo = defaultdict(list)
    for i, f in enumerate(faces):
        if f["size"] >= 44:
            by_photo[f["photo"]].append(i)
    names, cents, report = [], [], {}
    for n in d["roster"]:
        pool = [i for ph in tags[n] for i in by_photo[ph]]
        if len(pool) < 2:
            report[n] = {"tagged": len(tags[n]), "faces": 0}; continue
        lab = dlib.chinese_whispers_clustering([dlib.vector(emb[i].tolist()) for i in pool], 0.45)
        groups = defaultdict(list)
        for i, l in zip(pool, lab):
            groups[l].append(i)
        best = max(groups.values(), key=lambda g: len({faces[i]["photo"] for i in g}))
        c = emb[best].mean(0)
        names.append(n); cents.append(c)
        report[n] = {"tagged": len(tags[n]), "photos": len({faces[i]["photo"] for i in best}),
                     "spread": round(float(np.linalg.norm(emb[best] - c, axis=1).mean()), 3)}
    np.savez(p("refs.npz"), names=np.array(names), cents=np.array(cents))
    C = np.array(cents); D = np.linalg.norm(C[:, None] - C[None], axis=2); np.fill_diagonal(D, 9)
    for k, n in enumerate(names):
        report[n]["nearest"] = f"{names[int(D[k].argmin())]} {D[k].min():.2f}"
    save("refs_report.json", report)
    for n, r in report.items():
        print(f"  {n:<10} {r}")


# ---------------------------------------------------------------- person boxes (YOLO11n)

def _yolo_init():
    global sess
    import onnxruntime as ort
    so = ort.SessionOptions(); so.intra_op_num_threads = 1
    sess = ort.InferenceSession(p("models", "yolo11n.onnx"), so)


def persons(img, size=640):
    """[(x1, y1, x2, y2, score)] person boxes in image pixels."""
    import numpy as np
    from PIL import Image
    w, h = img.size; r = size / max(w, h)
    nw, nh = int(round(w * r)), int(round(h * r))
    canvas = Image.new("RGB", (size, size), (114, 114, 114))
    px, py = (size - nw) // 2, (size - nh) // 2
    canvas.paste(img.resize((nw, nh)), (px, py))
    x = np.asarray(canvas, dtype=np.float32).transpose(2, 0, 1)[None] / 255.0
    out = sess.run(None, {"images": x})[0][0]
    sc = out[4]; keep = sc > 0.30
    b, sc = out[:4, keep].T, sc[keep]
    boxes = np.stack([((b[:, 0] - b[:, 2] / 2 - px) / r).clip(0, w), ((b[:, 1] - b[:, 3] / 2 - py) / r).clip(0, h),
                      ((b[:, 0] + b[:, 2] / 2 - px) / r).clip(0, w), ((b[:, 1] + b[:, 3] / 2 - py) / r).clip(0, h)], 1)
    order = sc.argsort()[::-1]; res = []
    area = lambda k: (boxes[k, 2] - boxes[k, 0]) * (boxes[k, 3] - boxes[k, 1])
    while order.size:
        i = order[0]; res.append(i); rest = order[1:]
        xx1 = np.maximum(boxes[i, 0], boxes[rest, 0]); yy1 = np.maximum(boxes[i, 1], boxes[rest, 1])
        xx2 = np.minimum(boxes[i, 2], boxes[rest, 2]); yy2 = np.minimum(boxes[i, 3], boxes[rest, 3])
        inter = (xx2 - xx1).clip(0) * (yy2 - yy1).clip(0)
        order = rest[inter / (area(i) + area(rest) - inter + 1e-6) < 0.5]
    return [tuple(boxes[i]) + (float(sc[i]),) for i in res]


# ---------------------------------------------------------------- 8. blur

def _sharp(region):
    import numpy as np
    from PIL import ImageFilter
    lap = ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1, offset=128)
    g = region.convert("L")
    g = g.resize((max(1, g.width * 400 // max(1, g.height)), 400))
    return float((np.asarray(g.filter(lap), dtype=np.float32) - 128).var())


def _blur(pid):
    try:
        img = open_img(pid)
    except Exception:
        return pid, None
    w, h = img.size
    boxes = sorted(persons(img), key=lambda b: -(b[2] - b[0]) * (b[3] - b[1]))[:3]
    regions = [img.crop(tuple(int(v) for v in b[:4])) for b in boxes if (b[3] - b[1]) > h * 0.15]
    if not regions:
        regions = [img.crop((w // 4, h // 4, 3 * w // 4, 3 * h // 4))]
    return pid, max(_sharp(r) for r in regions)


def cmd_blur():
    from multiprocessing import Pool
    new = [i for i in ids_in("new.txt") if os.path.exists(p("photos", i + ".jpg"))]
    with Pool(os.cpu_count() or 4, initializer=_yolo_init) as pool:
        res = dict(pool.map(_blur, new, chunksize=4))
    save("blur.json", res)
    blurry = sorted(i for i, s in res.items() if s is not None and s < BLUR_MIN)
    save("blurry.json", blurry)
    print(f"new photos {len(res)}, blurry (< {BLUR_MIN}) {len(blurry)}")


# ---------------------------------------------------------------- 7b. numbers + 9. match
# Every person (body box >= 5% of the photo) is scanned once: body size, the jersey number read off
# her torso (front or back), torso colour, and - if her face is visible - its distance to every
# player's reference. Tags are then decided from face + number + kit colour:
#   face         strong face match (RADIUS/MARGIN), unless a trusted number says it's a teammate
#   face+number  weaker face match (< SOFT) backed by her own number
#   number       no usable face, her number read clearly on a jersey in this game's Pirates colour

def _body(job):
    pid, boxes = job
    img = open_img(pid); w, h = img.size; ps = persons(img); out = []
    for fb in boxes:
        fx, fy = (fb[0] + fb[2]) / 2, (fb[1] + fb[3]) / 2; best = None
        for (x1, y1, x2, y2, s) in ps:
            if x1 <= fx <= x2 and y1 <= fy <= y1 + 0.5 * (y2 - y1):   # face in the upper half of the body
                a = (x2 - x1) * (y2 - y1)
                if best is None or a < best:
                    best = a
        out.append(None if best is None else best / (w * h))
    return pid, out


def _scan_init():
    global ocr, REFC
    import numpy as np
    _face_init(); _yolo_init()
    from rapidocr_onnxruntime import RapidOCR
    ocr = RapidOCR()
    REFC = np.load(p("refs.npz"))["cents"]


def read_number(img, b):
    """Digits on the torso of person box b -> (number, confidence) or (None, 0)."""
    import numpy as np
    x1, y1, x2, y2 = b[:4]; h = y2 - y1
    crop = img.crop((int(x1), int(y1 + 0.12 * h), int(x2), int(y1 + 0.55 * h)))
    if crop.width < 24 or crop.height < 24:
        return None, 0.0
    if crop.height < 160:
        s = 160 / crop.height; crop = crop.resize((int(crop.width * s), 160))
    res, _ = ocr(np.asarray(crop)[:, :, ::-1])
    best = (None, 0.0)
    for _, text, conf in res or []:
        t = text.strip().replace("O", "0").replace("o", "0")
        if t.isdigit() and 1 <= len(t) <= 2 and float(conf) > best[1]:
            best = ("00" if t == "00" else (t.lstrip("0") or "0"), float(conf))
    return best


def torso_colour(img, b):
    import numpy as np
    x1, y1, x2, y2 = b[:4]; w, h = x2 - x1, y2 - y1
    c = img.crop((int(x1 + 0.25 * w), int(y1 + 0.2 * h), int(x2 - 0.25 * w), int(y1 + 0.5 * h)))
    return [int(v) for v in np.median(np.asarray(c).reshape(-1, 3), axis=0)]


def scan_photo(pid):
    import numpy as np
    try:
        img = open_img(pid)
    except Exception:
        return []
    W_, H_ = img.size; im = np.array(img); faces = []
    for k, r in enumerate(det(im, 1)):
        if r.width() < MIN_FACE:
            continue
        e = np.array(rec.compute_face_descriptor(im, sp(im, r), 1))
        pad = int(r.width() * 0.35); crop = f"{pid}_{k}.jpg"
        img.crop((max(0, r.left() - pad), max(0, r.top() - pad), min(W_, r.right() + pad),
                  min(H_, r.bottom() + pad))).resize((120, 120)).save(p("crops", crop), quality=85)
        faces.append({"c": ((r.left() + r.right()) / 2, (r.top() + r.bottom()) / 2),
                      "d": [round(float(x), 3) for x in np.linalg.norm(REFC - e, axis=1)], "crop": crop})
    out = []
    for (x1, y1, x2, y2, s) in persons(img):
        area = (x2 - x1) * (y2 - y1) / (W_ * H_)
        if area < 0.05:
            continue
        inside = [f for f in faces if x1 <= f["c"][0] <= x2 and y1 <= f["c"][1] <= y1 + 0.5 * (y2 - y1)]
        face = min(inside, key=lambda f: min(f["d"])) if inside else None
        num, conf = read_number(img, (x1, y1, x2, y2))
        out.append({"photo": pid, "box": [int(x1), int(y1), int(x2), int(y2)], "area": round(float(area), 3),
                    "num": num, "numconf": round(conf, 2), "colour": torso_colour(img, (x1, y1, x2, y2)),
                    "face": {"d": face["d"], "crop": face["crop"]} if face else None})
    return out


def scan(pids):
    from multiprocessing import Pool
    os.makedirs(p("crops"), exist_ok=True)
    with Pool(os.cpu_count() or 4, initializer=_scan_init) as pool:
        return [r for rr in pool.imap_unordered(scan_photo, pids, chunksize=4) for r in rr]


def face_pick(person, names):
    f = person["face"]
    if not f:
        return None, 9.0, 0.0
    d = f["d"]; o = sorted(range(len(d)), key=lambda i: d[i])
    return names[o[0]], d[o[0]], d[o[1]] - d[o[0]]


def learn_numbers(people, tags, names):
    """Each player's number = the number most often read on her jersey in photos she's tagged in."""
    from collections import Counter
    reads = defaultdict(Counter)
    for q in people:
        n, dist, marg = face_pick(q, names)
        if n and dist < RADIUS and marg > MARGIN and n in tags.get(q["photo"], []) and q["num"] and q["numconf"] >= NUM_OK:
            reads[n][q["num"]] += 1
    numbers, owner = {}, defaultdict(list)
    for n in names:
        if reads[n]:
            num, k = reads[n].most_common(1)[0]; share = k / sum(reads[n].values())
            numbers[n] = {"num": num, "reads": k, "share": round(share, 2), "seen": dict(reads[n].most_common(4))}
            if share >= 0.5 and k >= 4:
                owner[num].append(n)
    return numbers, {num: ns[0] for num, ns in owner.items() if len(ns) == 1}


def game_numbers(people, names, roster):
    """Numbers for ONE game: the roster, except where a player's face-confirmed photos in this game
    clearly show another number (>= 3 reads, >= 60 %) - e.g. a borrowed jersey or a new kit."""
    from collections import Counter
    reads = defaultdict(Counter)
    for q in people:
        n, dist, marg = face_pick(q, names)
        if n and dist < RADIUS and marg > MARGIN and q["num"] and q["numconf"] >= NUM_OK:
            reads[n][q["num"]] += 1
    nums = dict(roster); changed = {}
    for n, c in reads.items():
        num, k = c.most_common(1)[0]
        if k >= 3 and k / sum(c.values()) >= 0.6 and nums.get(num) != n:
            for old in [x for x, who in nums.items() if who == n or x == num]:
                del nums[old]
            nums[num] = n; changed[n] = num
    return nums, changed


def decide(people, tags, names, trusted, kit):
    """[(player, photo, rule, person)] for photos not yet tagged with that player. kit: photo -> RGB."""
    out, seen = [], set()
    for q in people:
        if q["area"] < MIN_AREA:
            continue
        ph, have = q["photo"], set(tags.get(q["photo"], []))
        n, dist, marg = face_pick(q, names)
        says = trusted.get(q["num"]) if q["num"] and q["numconf"] >= NUM_OK else None
        pick = None
        if n and dist < RADIUS and marg > MARGIN:
            if says and says != n:
                continue                                  # her number says it's a teammate
            pick = (n, "face")
        elif n and dist < SOFT and marg > 0.02 and says == n:
            pick = (n, "face+number")
        elif says and q["numconf"] >= NUM_ONLY and (not n or dist >= SOFT) and kit.get(ph):
            if sum((a - b) ** 2 for a, b in zip(q["colour"], kit[ph])) ** 0.5 <= COLOUR_MAX:
                pick = (says, "number")
        if pick and pick[0] not in have and (pick[0], ph) not in seen:
            seen.add((pick[0], ph)); out.append((pick[0], ph, pick[1], q))
    return out


def _who(q, names, nums):
    """Who a person box clearly is (strong face, or a trusted jersey number), else None."""
    n, dist, marg = face_pick(q, names)
    if n and dist < RADIUS and marg > MARGIN:
        return n
    return nums.get(q["num"]) if q["num"] and q["numconf"] >= NUM_OK else None


def _same_person(a, b):
    """Same player in neighbouring burst frames: box centre moved < 12 % of the frame, size within x1.7."""
    fa = ((a["box"][2] - a["box"][0]) * (a["box"][3] - a["box"][1]) / a["area"]) ** 0.5    # sqrt(frame area)
    ca = ((a["box"][0] + a["box"][2]) / 2, (a["box"][1] + a["box"][3]) / 2)
    cb = ((b["box"][0] + b["box"][2]) / 2, (b["box"][1] + b["box"][3]) / 2)
    move = ((ca[0] - cb[0]) ** 2 + (ca[1] - cb[1]) ** 2) ** 0.5 / fa
    return move < 0.08 and 1 / 1.5 <= b["area"] / a["area"] <= 1.5, move


def burst_tags(people, tagged, times, names, nums_of, kit):
    """Burst rule: a player identified in one frame of a burst is followed frame by frame (same body box,
    barely moved) and tagged in the burst's other frames - even with her face turned away. The trail stops
    at a body that is someone else (a visible face that isn't hers, another number) or isn't in this game's Pirates
    kit colour - opponents guarding her stand just as close. tagged: photo -> players;
    nums_of: photo -> that game's numbers; kit: photo -> Pirates kit RGB (no kit colour = no burst tags)."""
    by = defaultdict(list)
    for q in people:
        by[q["photo"]].append(q)
    out, used = [], set()
    for b in bursts(times):
        for P in sorted(set().union(*(tagged.get(x, set()) for x in b))):
            for i, pid in enumerate(b):
                if P not in tagged.get(pid, set()):
                    continue
                me = [q for q in by[pid] if _who(q, names, nums_of(pid)) == P]
                if not me:
                    continue
                for step in (-1, 1):
                    cur, j = me[0], i + step
                    while 0 <= j < len(b) and P not in tagged.get(b[j], set()):
                        near = [(m, q) for q in by[b[j]] for ok, m in [_same_person(cur, q)] if ok]
                        if not near:
                            break
                        q = min(near, key=lambda t: t[0])[1]
                        w = _who(q, names, nums_of(b[j]))
                        other_num = q["num"] and q["numconf"] >= NUM_OK and nums_of(b[j]).get(q["num"]) != P
                        k = kit.get(b[j])
                        off_kit = not k or sum((x - y) ** 2 for x, y in zip(q["colour"], k)) ** 0.5 > COLOUR_MAX
                        fn, fd, _ = face_pick(q, names)
                        not_her = q["face"] and (fn != P or fd >= SOFT)         # a visible face must look like her
                        if (w and w != P) or not_her or other_num or off_kit or (b[j], tuple(q["box"])) in used:
                            break
                        if q["area"] >= MIN_AREA:
                            used.add((b[j], tuple(q["box"]))); out.append((P, b[j], "burst", q))
                            tagged.setdefault(b[j], set()).add(P)
                        cur, j = q, j + step
    return out


def kit_colours(people, tags, names, group):
    """Pirates kit colour per group (folder) = median torso colour of confirmed face matches."""
    cols = defaultdict(list)
    for q in people:
        n, dist, marg = face_pick(q, names)
        if n and dist < RADIUS and marg > MARGIN and (not tags or n in tags.get(q["photo"], [n])):
            cols[group(q["photo"])].append(q["colour"])
    med = lambda v: sorted(v)[len(v) // 2]
    return {g: [med([c[i] for c in cs]) for i in range(3)] for g, cs in cols.items() if len(cs) >= 5}


def cmd_numbers():
    """Learn the jersey numbers from the reference photos -> numbers.json (kept in $WORK only)."""
    import numpy as np
    d = load("albums.json"); names = [str(n) for n in np.load(p("refs.npz"))["names"]]
    tags = {it["id"]: it.get("players", []) for a in d["albums"] for it in a["items"]}
    refs = [x for x in ids_in("refs.txt") if os.path.exists(p("photos", x + ".jpg"))]
    roster = os.environ.get("PIRATES_NUMBERS", "").strip()      # "Name:12,Name:7" from the owner (private)
    if roster:
        trusted = {}
        for part in roster.split(","):
            if ":" in part:
                n, num = (x.strip() for x in part.split(":", 1))
                if n in names and num.isdigit():
                    trusted[num.lstrip("0") or "0"] = n
        save("numbers.json", {"numbers": {}, "trusted": trusted, "source": "owner"})
        print("jersey numbers from the owner:", len(trusted), "players")
        return
    numbers, trusted = learn_numbers(scan(refs), tags, names)
    save("numbers.json", {"numbers": numbers, "trusted": trusted, "source": "learned"})
    print("jersey numbers learned:", {n: v["num"] for n, v in numbers.items()}, "| trusted:", trusted)


def cmd_match():
    import numpy as np
    names = [str(n) for n in np.load(p("refs.npz"))["names"]]
    trusted = load("numbers.json")["trusted"] if os.path.exists(p("numbers.json")) else {}
    todo = sorted(set(ids_in("new.txt")) - set(load("blurry.json")))
    pend = load("pending.json")
    plan = load("plan.json") if os.path.exists(p("plan.json")) else {"moves": []}
    folder = {f["id"]: f.get("folderName", "") for f in pend["loose"] + pend["inFolders"]}
    folder.update({m["id"]: m["folder"] for m in plan["moves"]})
    people = scan(todo)
    kit_by_folder = kit_colours(people, {}, names, lambda ph: folder.get(ph, ""))
    kit = {ph: kit_by_folder.get(folder.get(ph, "")) for ph in todo}
    picks, nums_g = [], {}
    for g in sorted({folder.get(ph, "") for ph in todo}):          # numbers can change game to game
        gp = [q for q in people if folder.get(q["photo"], "") == g]
        nums_g[g], changed = game_numbers(gp, names, trusted)
        if changed:
            print(f"  {g}: different number this game for {len(changed)} player(s)")
        picks += decide(gp, {}, names, nums_g[g], kit)
    tagged = defaultdict(set)
    for n, ph, _, _ in picks:
        tagged[ph].add(n)
    picks += burst_tags(people, tagged, capture_times(todo), names, lambda ph: nums_g.get(folder.get(ph, ""), {}), kit)
    tags, detail = defaultdict(set), defaultdict(list)
    from collections import Counter
    rules = Counter()
    for n, ph, rule, q in picks:
        tags[n].add(ph); rules[rule] += 1
        detail[n].append({"photo": ph, "rule": rule, "dist": face_pick(q, names)[1] if q["face"] else None,
                          "num": q["num"], "crop": q["face"]["crop"] if q["face"] else None, "box": q["box"]})
    save("tags_new.json", {n: sorted(v) for n, v in tags.items()})
    save("tag_detail.json", detail)
    print({n: len(v) for n, v in sorted(tags.items())}, "photos tagged:",
          len(set().union(*tags.values())) if tags else 0, "of", len(todo), "| by rule:", dict(rules))


# ---------------------------------------------------------------- 10. review

def review_sheets(detail, meta, out_dir, title="new photos"):
    """One numbered sheet per player. Face crops where there's a face, else her torso (number tags)."""
    from PIL import Image, ImageDraw
    os.makedirs(out_dir, exist_ok=True); index = {}
    order = {"face": 0, "face+number": 1, "number": 2, "burst": 3}
    for n, rows in detail.items():
        rows = sorted(rows, key=lambda r: (order[r["rule"]], r["dist"] if r["dist"] is not None else 9))
        cols, cell = 8, 120
        sheet = Image.new("RGB", (cols * cell, ((len(rows) + cols - 1) // cols) * (cell + 26) + 30), "white")
        dr = ImageDraw.Draw(sheet)
        dr.text((6, 8), f"{n} - {len(rows)} {title} (face matches first, then face+number, number only, burst)", fill="black")
        index[n] = []
        for k, r in enumerate(rows):
            x, y = (k % cols) * cell, 30 + (k // cols) * (cell + 26)
            if r["crop"] and os.path.exists(p("crops", r["crop"])):
                tile = Image.open(p("crops", r["crop"]))
            elif get_photo(r["photo"]):
                tile = open_img(r["photo"]).crop(tuple(r["box"])); tile.thumbnail((cell, cell))
            else:
                tile = Image.new("RGB", (cell, cell), "grey")
            sheet.paste(tile, (x, y))
            nm = meta.get(r["photo"], {}).get("name", r["photo"])
            tag = {"face": "", "face+number": f" #{r['num']}+face", "number": f" #{r['num']} only", "burst": " burst"}[r["rule"]]
            dr.text((x + 3, y + cell), f"{k + 1}  {nm[:12]}", fill="black")
            dr.text((x + 3, y + cell + 12), tag, fill="purple")
            index[n].append({"n": k + 1, **{kk: r[kk] for kk in ("photo", "rule", "dist", "num")}, "file": nm,
                             "game": meta.get(r["photo"], {}).get("game", "")})
        sheet.save(os.path.join(out_dir, f"{n}.jpg"), quality=85)
    with open(os.path.join(out_dir, "index.json"), "w") as f:
        json.dump(index, f, indent=1, default=float)
    return index


def cmd_review():
    pend = load("pending.json")
    plan = load("plan.json") if os.path.exists(p("plan.json")) else {"moves": []}
    folder = {m["id"]: m["folder"] for m in plan["moves"]}
    meta = {f["id"]: {"name": f["name"], "game": folder.get(f["id"]) or f.get("folderName", "")}
            for f in pend["loose"] + pend["inFolders"]}
    index = review_sheets(load("tag_detail.json"), meta, p("review"))
    print({n: len(v) for n, v in index.items()})


# ---------------------------------------------------------------- 11. apply

def cmd_apply():
    pend = load("pending.json")
    if "--mark-only" not in sys.argv:
        tags = load("tags_new.json")
        if tags:
            r = api("addTags", tags=tags)
            print("tags added:", r["added"], "totals:", r["counts"])
        blurry = load("blurry.json")
        moved = 0
        for i in range(0, len(blurry), 150):
            batch = [{"id": b, "to": BLURRY_FOLDER_ID} for b in blurry[i:i + 150]]
            while batch:
                r = api("organise", moves=batch); moved += r["moved"]
                batch = batch[len(batch) - r["remaining"]:] if r["remaining"] else []
        print(f"blurry photos moved to review folder: {moved}/{len(blurry)}")
    r = api("markProcessed", until=pend["now"])
    print("watermark now", r["since"])


# ---------------------------------------------------------------- covers (album thumbnails)
# One cover per game folder: a sharp action shot of ONE player - running stride, ball close by,
# whole body in frame. Players rotate: oldest album first, nobody repeats until every player has
# had a cover. The page draws the crest, date and game over it; we only store
# {photo, x, y (focus %), player} via the setCovers action.

TOP5_POOL = 90                  # photos of each player scored for her Top 5 (spread over all her games)
TOP5_FACE = 0.40                # Top 5: face must clearly be her (same bar as a face tag)
TOP5_FACE_W = 0.03              # ...and prominent: face width >= 3 % of the photo width
TOP5_SHARP = 45                 # ...and sharp: a tight face crop scores far lower than a body (~40-150 in focus)
COVER_POOL = 40            # candidate photos checked per player per album
COVER_MIN_SCORE = 0.35     # below this a shot isn't "in action" enough; try the next player


def letterbox(img, size):
    import numpy as np
    from PIL import Image
    w, h = img.size; r = size / max(w, h)
    nw, nh = int(round(w * r)), int(round(h * r))
    canvas = Image.new("RGB", (size, size), (114, 114, 114))
    px, py = (size - nw) // 2, (size - nh) // 2
    canvas.paste(img.resize((nw, nh)), (px, py))
    return np.asarray(canvas, dtype=np.float32).transpose(2, 0, 1)[None] / 255.0, r, px, py


def nms(boxes, sc, thr=0.5):
    import numpy as np
    order = sc.argsort()[::-1]; keep = []
    area = lambda k: (boxes[k, 2] - boxes[k, 0]) * (boxes[k, 3] - boxes[k, 1])
    while order.size:
        i = order[0]; keep.append(i); rest = order[1:]
        xx1 = np.maximum(boxes[i, 0], boxes[rest, 0]); yy1 = np.maximum(boxes[i, 1], boxes[rest, 1])
        xx2 = np.minimum(boxes[i, 2], boxes[rest, 2]); yy2 = np.minimum(boxes[i, 3], boxes[rest, 3])
        inter = (xx2 - xx1).clip(0) * (yy2 - yy1).clip(0)
        order = rest[inter / (area(i) + area(rest) - inter + 1e-6) < thr]
    return keep


def decode(out, r, px, py, w, h, conf_row, thr):
    import numpy as np
    sc = out[conf_row]; keep = sc > thr
    b = out[:4, keep].T; sc = sc[keep]
    boxes = np.stack([((b[:, 0] - b[:, 2] / 2 - px) / r).clip(0, w), ((b[:, 1] - b[:, 3] / 2 - py) / r).clip(0, h),
                      ((b[:, 0] + b[:, 2] / 2 - px) / r).clip(0, w), ((b[:, 1] + b[:, 3] / 2 - py) / r).clip(0, h)], 1)
    return boxes, sc, keep


def balls(img):
    """Basketball boxes (COCO 'sports ball'), detected at 960 px so a ball across the court still shows."""
    x, r, px, py = letterbox(img, 960)
    out = sess.run(None, {"images": x})[0][0]
    boxes, sc, _ = decode(out, r, px, py, *img.size, 4 + 32, 0.20)
    return [tuple(boxes[i]) + (float(sc[i]),) for i in nms(boxes, sc)]


def poses(img):
    """[(box(4), score, keypoints 17x3 in image px)] from YOLO11n-pose."""
    import numpy as np
    x, r, px, py = letterbox(img, 640)
    out = psess.run(None, {"images": x})[0][0]
    boxes, sc, keep = decode(out, r, px, py, *img.size, 4, 0.30)
    k = out[5:, keep].T.reshape(-1, 17, 3).copy()
    k[:, :, 0] = (k[:, :, 0] - px) / r; k[:, :, 1] = (k[:, :, 1] - py) / r
    return [(boxes[i], float(sc[i]), k[i]) for i in nms(boxes, sc)]


def _cover_init():
    global psess, REF
    import numpy as np, onnxruntime as ort
    _yolo_init(); _face_init()
    so = ort.SessionOptions(); so.intra_op_num_threads = 1
    psess = ort.InferenceSession(p("models", "yolo11n-pose.onnx"), so)
    r = np.load(p("refs.npz")); REF = dict(zip([str(n) for n in r["names"]], r["cents"]))


def _angle(a, b, c):
    import numpy as np
    v1, v2 = a[:2] - b[:2], c[:2] - b[:2]
    return float(np.degrees(np.arccos(np.clip(v1 @ v2 / (np.linalg.norm(v1) * np.linalg.norm(v2) + 1e-6), -1, 1))))


def _cover(job):
    """Score one photo as a cover for `player`. None if she isn't found or the shot doesn't qualify."""
    import numpy as np
    pid, player = job
    try:
        img = open_img(pid)
    except Exception:
        return None
    W_, H_ = img.size; im = np.array(img)
    best = None                                   # her face = closest face to her reference
    for r in det(im, 1):
        if r.width() < MIN_FACE:
            continue
        e = np.array(rec.compute_face_descriptor(im, sp(im, r), 1))
        d = float(np.linalg.norm(e - REF[player]))
        if best is None or d < best[0]:
            best = (d, r)
    if not best or best[0] > 0.45:
        return None
    fr = best[1]; fx, fy = (fr.left() + fr.right()) / 2, (fr.top() + fr.bottom()) / 2
    mine = [(b, s, k) for b, s, k in poses(img)
            if b[0] <= fx <= b[2] and b[1] <= fy <= b[1] + 0.4 * (b[3] - b[1])]
    if not mine:
        return None
    b, _, k = min(mine, key=lambda t: (t[0][2] - t[0][0]) * (t[0][3] - t[0][1]))
    bw, bh = b[2] - b[0], b[3] - b[1]
    area = bw * bh / (W_ * H_)
    hip_l, hip_r, kn_l, kn_r, an_l, an_r = k[11], k[12], k[13], k[14], k[15], k[16]
    legs = min(kn_l[2], kn_r[2], an_l[2], an_r[2]) > 0.45 and b[3] < H_ - 2   # both legs + feet in frame
    stride = abs(an_l[0] - an_r[0]) / bh                 # feet apart front-to-back
    lift = abs(an_l[1] - an_r[1]) / bh                   # one foot off the floor
    ang_l, ang_r = _angle(hip_l, kn_l, an_l), _angle(hip_r, kn_r, an_r)
    bend = max(0.0, 165 - min(ang_l, ang_r)) / 60       # knee drive
    asym = min(abs(ang_l - ang_r) / 50, 1.0)             # legs doing different things = mid-stride
    # running = one foot up and knees working unevenly; a wide flat-footed stance is not running
    action = min(lift, 0.3) * 3.0 + asym * 0.6 + min(stride, 0.5) * 0.5 + min(bend, 1.0) * 0.2
    near = [bl for bl in balls(img)
            if b[0] - 0.6 * bw <= (bl[0] + bl[2]) / 2 <= b[2] + 0.6 * bw and b[1] - 0.2 * bh <= (bl[1] + bl[3]) / 2 <= b[3]]
    bb = max(near, key=lambda bl: bl[4]) if near else None
    ball = bb[4] if bb else 0.0
    sharp = _sharp(img.crop(tuple(int(v) for v in b)))
    ok = legs and ball >= 0.25 and sharp >= BLUR_MIN and 0.05 <= area <= 0.55
    score = action + 0.3 * ball + 0.15 * min(sharp / 800, 1) + (0.1 if 0.12 <= area <= 0.4 else 0)
    return {"photo": pid, "player": player, "ok": bool(ok), "score": round(score, 3), "action": round(action, 3),
            "stride": round(stride, 2), "lift": round(lift, 2), "bend": round(bend, 2), "ball": round(ball, 2),
            "sharp": round(sharp), "area": round(area, 3), "face_dist": round(best[0], 3),
            "asym": round(asym, 2),
            # crop focus: across, midway between her and the ball; down, her upper body
            "x": round(100 * ((b[0] + b[2]) / 2 + ((bb[0] + bb[2]) / 2 if bb else (b[0] + b[2]) / 2)) / 2 / W_),
            "y": round(100 * (b[1] + 0.4 * bh) / H_),   # upper body: the caption covers the bottom
            "box": [int(v) for v in b]}


def cmd_covers():
    """Pick covers for albums that don't have a valid one (`--rebuild`: all albums). Writes covers.json
    and covers/sheet.jpg for a visual check; `covers --apply` saves them to the gallery."""
    import numpy as np
    from multiprocessing import Pool
    if "--apply" in sys.argv:
        plan = load("covers.json")
        if plan["set"]:
            r = api("setCovers", covers=plan["set"])
            print("covers saved:", r["set"])
        return
    rebuild = "--rebuild" in sys.argv
    d = listing(); roster = list(d["roster"])
    have = set(str(n) for n in np.load(p("refs.npz"))["names"])
    albums = sorted([a for a in d["albums"] if a["id"] != "more" and a["items"]],
                    key=lambda a: (a["date"], a["title"]))
    used, history, chosen, report = set(), [], {}, []

    def register(name):
        nonlocal used
        used.add(name); history.append(name)
        if set(roster) <= used:
            used = set()                                   # everyone has had a turn: new round

    pool = Pool(os.cpu_count() or 4, initializer=_cover_init)
    for a in albums:
        ids = {it["id"] for it in a["items"]}
        cur = a.get("cover")
        if cur and not rebuild and cur.get("photo") in ids and cur.get("player"):
            register(cur["player"]); report.append((a, cur, "kept")); continue
        solo = defaultdict(list); anyt = defaultdict(list)
        for it in a["items"]:
            for n in it.get("players", []):
                anyt[n].append(it["id"])
                if len(it["players"]) == 1:
                    solo[n].append(it["id"])
        fresh = [n for n in roster if n not in used and n in have and anyt[n]]
        again = [n for n in roster if n in used and n in have and anyt[n]]
        # in a round, try first the players with the most solo shots in this game (best odds)
        order = sorted(fresh, key=lambda n: -len(solo[n])) + sorted(again, key=lambda n: history.index(n))
        pick = None
        for n in order:
            good = candidates(a, n, pool)
            if good:
                pick = good[0]; pick["alternates"] = [{k: g[k] for k in ("photo", "x", "y", "score")} for g in good[1:6]]
                break
            print(f"  {a['date']} {a['title']}: no action shot of {n} with the ball - next player")
        if pick:
            register(pick["player"]); chosen[a["id"]] = pick; report.append((a, pick, "new"))
        else:
            report.append((a, None, "none"))
    pool.close()
    save("covers.json", {"set": {aid: {k: c[k] for k in ("photo", "x", "y", "player")} for aid, c in chosen.items()},
                         "detail": chosen})
    sheet(report); alt_sheet(report)
    for a, c, how in report:
        who = c["player"] if c else "-"
        extra = f"score {c['score']} lift {c['lift']} asym {c['asym']} ball {c['ball']}" if how == "new" else ""
        print(f"{a['date']} {a['title']:<28} {how:<5} {who:<10} {extra}")


def candidates(a, n, pool):
    """Scored cover candidates of player n in album a, best first (qualifying ones only)."""
    solo = [it["id"] for it in a["items"] if it.get("players") == [n]]
    cands = solo or [it["id"] for it in a["items"] if n in it.get("players", [])]
    step = max(1, len(cands) // COVER_POOL); cands = cands[::step][:COVER_POOL]
    with cf.ThreadPoolExecutor(16) as ex:
        list(ex.map(get_photo, cands))
    res = [r for r in pool.map(_cover, [(c, n) for c in cands]) if r]
    return sorted([r for r in res if r["ok"] and r["score"] >= COVER_MIN_SCORE], key=lambda r: -r["score"])


def cmd_covers_try():
    """`covers_try <albumId> <Player>`: re-pick one album's cover from a given player (e.g. when the
    automatic pick looks wrong). Check the rotation yourself: use a player who hasn't had a cover
    this round. Redraws covers/alts.jpg for that album; then covers_pick / covers --apply."""
    from multiprocessing import Pool
    aid, n = sys.argv[2], sys.argv[3]
    d = load("albums.json"); a = next(x for x in d["albums"] if x["id"] == aid)
    with Pool(os.cpu_count() or 4, initializer=_cover_init) as pool:
        good = candidates(a, n, pool)
    if not good:
        sys.exit(f"no qualifying action shot of {n} in {a['title']}")
    plan = load("covers.json")
    pick = good[0]; pick["alternates"] = [{k: g[k] for k in ("photo", "x", "y", "score")} for g in good[1:6]]
    plan["detail"][aid] = pick; plan["set"][aid] = {k: pick[k] for k in ("photo", "x", "y", "player")}
    save("covers.json", plan); alt_sheet([(a, pick, "new")])
    print(a["title"], "->", n, len(good), "options; see covers/alts.jpg")


def cmd_covers_pick():
    """`covers_pick <albumId> <n>`: swap an album's cover for alternate n (1-5) from covers/alts.jpg."""
    plan = load("covers.json"); aid, n = sys.argv[2], int(sys.argv[3])
    c = plan["detail"][aid]; alt = c["alternates"][n - 1]
    plan["set"][aid] = {"photo": alt["photo"], "x": alt["x"], "y": alt["y"], "player": c["player"]}
    save("covers.json", plan); print("album", aid, "->", plan["set"][aid])


def alt_sheet(report):
    """One row per new cover: the pick (0) then alternates 1-5, cropped as the page will show them."""
    from PIL import Image, ImageDraw
    cw, ch = 240, 180; rows = [(a, c) for a, c, how in report if how == "new"]
    out = Image.new("RGB", (6 * cw, max(1, len(rows)) * (ch + 20)), "white"); dr = ImageDraw.Draw(out)
    for r, (a, c) in enumerate(rows):
        for k, alt in enumerate([c] + c.get("alternates", [])):
            if get_photo(alt["photo"]):
                out.paste(crop43(alt, cw, ch), (k * cw, r * (ch + 20)))
            dr.text((k * cw + 4, r * (ch + 20) + ch + 4), f"{k}  {a['date']} {a['title'][:18]} {c['player']}" if k == 0 else str(k), fill="black")
    out.save(p("covers", "alts.jpg"), quality=85)


def crop43(c, cw, ch):
    img = open_img(c["photo"]); w, h = img.size
    s = max(cw / w, ch / h); img = img.resize((int(w * s), int(h * s)))
    x0 = min(max(0, int(img.width * c["x"] / 100 - cw / 2)), img.width - cw)
    y0 = min(max(0, int(img.height * c["y"] / 100 - ch / 2)), img.height - ch)
    return img.crop((x0, y0, x0 + cw, y0 + ch))


def sheet(report):
    """Contact sheet of the covers as the page will crop them (4:3 around the focus point)."""
    from PIL import Image, ImageDraw
    os.makedirs(p("covers"), exist_ok=True)
    cw, ch = 400, 300; tiles = []
    for a, c, how in report:
        tile = Image.new("RGB", (cw, ch + 22), "white"); dr = ImageDraw.Draw(tile)
        if c and get_photo(c["photo"]):
            img = open_img(c["photo"]); w, h = img.size
            s = max(cw / w, ch / h); img = img.resize((int(w * s), int(h * s)))
            x0 = min(max(0, int(img.width * c["x"] / 100 - cw / 2)), img.width - cw)
            y0 = min(max(0, int(img.height * c["y"] / 100 - ch / 2)), img.height - ch)
            tile.paste(img.crop((x0, y0, x0 + cw, y0 + ch)), (0, 0))
        dr.text((4, ch + 5), f"{a['date']} {a['title'][:26]} - {c['player'] if c else 'NONE'} ({how})", fill="black")
        tiles.append(tile)
    cols = 3; out = Image.new("RGB", (cols * cw, ((len(tiles) + cols - 1) // cols) * (ch + 22)), "white")
    for i, t in enumerate(tiles):
        out.paste(t, ((i % cols) * cw, (i // cols) * (ch + 22)))
    out.save(p("covers", "sheet.jpg"), quality=85)


# ---------------------------------------------------------------- Top 5 per player (highlights)

TOP5_RELAXED = (0.45, 0.02, 35)  # second pass for a player with < 5 picks: face distance, width, sharpness


def _top5(job):
    """Score one photo for player's Top 5: a clear, prominent face that is hers, a ball in her hands
    (best) or at least in frame. None if it doesn't qualify."""
    import numpy as np
    pid, player = job[:2]
    max_d, min_w, min_sharp = job[2] if len(job) > 2 else (TOP5_FACE, TOP5_FACE_W, TOP5_SHARP)
    try:
        img = open_img(pid)
    except Exception:
        return None
    W_, H_ = img.size; im = np.array(img)
    best = None
    for r in det(im, 1):
        if r.width() < MIN_FACE:
            continue
        e = np.array(rec.compute_face_descriptor(im, sp(im, r), 1))
        d = float(np.linalg.norm(e - REF[player]))
        if best is None or d < best[0]:
            best = (d, r)
    if not best or best[0] > max_d:
        return None
    d, fr = best
    fw = fr.width() / W_
    face_sharp = _sharp(img.crop((max(0, fr.left()), max(0, fr.top()), min(W_, fr.right()), min(H_, fr.bottom()))))
    if fw < min_w or face_sharp < min_sharp:
        return None
    bl = balls(img)
    if not bl:
        return None
    fx, fy = (fr.left() + fr.right()) / 2, (fr.top() + fr.bottom()) / 2
    mine = [(b, sc, k) for b, sc, k in poses(img)
            if b[0] <= fx <= b[2] and b[1] <= fy <= b[1] + 0.4 * (b[3] - b[1])]
    in_hand, ball, bb = 0.0, max(x[4] for x in bl), max(bl, key=lambda x: x[4])
    if mine:
        b, _, k = min(mine, key=lambda t: (t[0][2] - t[0][0]) * (t[0][3] - t[0][1]))
        bh = b[3] - b[1]
        for x in bl:                                    # a ball within reach of either wrist = in her hands
            cx, cy, rad = (x[0] + x[2]) / 2, (x[1] + x[3]) / 2, max(x[2] - x[0], x[3] - x[1])
            for w in (k[9], k[10]):
                if w[2] > 0.3 and ((w[0] - cx) ** 2 + (w[1] - cy) ** 2) ** 0.5 < max(1.2 * rad, 0.12 * bh):
                    if x[4] >= in_hand:
                        in_hand, bb = x[4], x
    prominence = min(fw / 0.08, 1.0)
    score = (1.0 if in_hand else 0.0) + 0.4 * (in_hand or ball) + 1.0 * prominence \
        + 0.3 * min(face_sharp / 150, 1) + 0.3 * max(0.0, 1 - d / TOP5_FACE)
    # crop focus for the page's square tiles: between her face and the ball
    bx, by = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
    return {"photo": pid, "player": player, "score": round(score, 3), "in_hand": bool(in_hand),
            "ball": round(float(in_hand or ball), 2), "face_w": round(fw, 3), "face_dist": round(d, 3),
            "face_sharp": round(face_sharp), "x": round(100 * (fx + bx) / 2 / W_), "y": round(100 * (fy * 0.6 + by * 0.4) / H_)}


def cmd_top5():
    """Pick each player's Top 5 action shots -> top5.json + top5/<Name>.jpg; `top5 --apply` saves them.
    Rules: face clearly hers and prominent, ball in hand preferred (else in frame), sharp face; no two
    shots from the same moment (30 s) and at most 2 from one game. `--new`: only re-check the current
    picks plus this run's newly tagged photos (for the scheduled run)."""
    import numpy as np
    from multiprocessing import Pool
    if "--apply" in sys.argv:
        plan = load("top5.json")
        r = api("setTop5", top5={n: [{k: c[k] for k in ("photo", "x", "y")} for c in v] for n, v in plan.items()})
        if "set" not in r:
            sys.exit("Apps Script is out of date (no setTop5): the owner needs to paste and redeploy scripts/pirates-gallery.gs")
        print("top 5 saved:", r["set"], "players")
        return
    d = listing(); have = set(str(n) for n in np.load(p("refs.npz"))["names"])
    game, by = {}, defaultdict(list)
    for a in d["albums"]:
        for it in a["items"]:
            game[it["id"]] = a["id"]
            for n in it.get("players", []):
                if it["type"] == "image":
                    by[n].append((len(it["players"]), it["id"]))
    cur = d.get("top5") or {}
    newt = load("tags_new.json") if "--new" in sys.argv and os.path.exists(p("tags_new.json")) else None
    os.makedirs(p("photos"), exist_ok=True)
    out, pool = {}, Pool(os.cpu_count() or 4, initializer=_cover_init)
    for n in d["roster"]:
        if n not in have or not by[n]:
            continue
        if newt is not None:
            if not newt.get(n):
                continue
            cands = [c["photo"] for c in cur.get(n, [])] + newt[n]
        else:                                          # fewest other players first, spread over all games
            ph = [x for _, x in sorted(by[n])]
            step = max(1, len(ph) // TOP5_POOL); cands = ph[::step][:TOP5_POOL]
        with cf.ThreadPoolExecutor(16) as ex:
            list(ex.map(get_photo, cands))
        cands = list(dict.fromkeys(cands))
        res = sorted([r for r in pool.map(_top5, [(c, n) for c in cands]) if r], key=lambda r: -r["score"])
        picks = _pick5(res, game)
        if len(picks) < 5 and newt is None:              # few clean shots: one more pass, slightly relaxed
            more = [r for r in pool.map(_top5, [(c, n, TOP5_RELAXED) for c in cands]) if r]
            more = sorted([dict(r, relaxed=True) for r in more if r["photo"] not in {q["photo"] for q in res}],
                          key=lambda r: -r["score"])
            res += more; picks = _pick5(picks + more, game)
        out[n] = picks
        print(f"  {n:<10} scored {len(cands):>3}  qualifying {len(res):>3}  picked {len(picks)} "
              f"({sum(r['in_hand'] for r in picks)} ball in hand)")
    pool.close()
    if newt is not None:
        out = {**{n: [dict(c, player=n) for c in v] for n, v in cur.items() if n not in out}, **out}
    save("top5.json", out)
    top5_sheets(out)


def _pick5(res, game):
    """Best 5 in score order: no two within 30 s (same play), at most 2 from one game."""
    times = capture_times([r["photo"] for r in res])
    picks, per_game = [], defaultdict(int)
    for r in res:
        t = times.get(r["photo"])
        if per_game[game.get(r["photo"])] >= 2:
            continue
        if t is not None and any(abs(t - times.get(q["photo"], -1e9)) < 30 for q in picks):
            continue
        picks.append(r); per_game[game.get(r["photo"])] += 1
        if len(picks) == 5:
            break
    return picks


def top5_sheets(out):
    """One strip per player: her 5 picks as the page crops them (square around the focus point)."""
    from PIL import Image, ImageDraw
    os.makedirs(p("top5"), exist_ok=True); cell = 300
    for n, picks in out.items():
        strip = Image.new("RGB", (5 * cell, cell + 24), "white"); dr = ImageDraw.Draw(strip)
        for i, c in enumerate(picks):
            if get_photo(c["photo"]):
                strip.paste(crop43(c, cell, cell), (i * cell, 0))
            label = f"{i + 1}  {'in hand' if c.get('in_hand') else 'in frame'}  face {c.get('face_w', '')}"
            dr.text((i * cell + 4, cell + 6), label, fill="black")
        strip.save(p("top5", f"{n}.jpg"), quality=85)


# ---------------------------------------------------------------- 12. verify / 13. clean

def cmd_results():
    """gallery.py results <albumId> <our score> <their score> [Name:pts ...]  -> final score + top scorer(s).
    gallery.py results <albumId> clear  removes it. Read the numbers off the owner's scorecard screenshot."""
    a = sys.argv[2:]
    if len(a) == 2 and a[1] == "clear":
        r = api("setResults", results={a[0]: None})
    else:
        top = [{"name": t.rsplit(":", 1)[0], "pts": int(t.rsplit(":", 1)[1])} for t in a[3:]]
        r = api("setResults", results={a[0]: {"us": int(a[1]), "them": int(a[2]), "top": top}})
    print("results set:", r["set"], "| albums with results:", len(r["results"]))


STAT_KEYS = ("no", "pts", "ft", "p2", "p3", "pf", "tf")


def cmd_stats():
    """gallery.py stats <file.json>  -> final score, top scorer(s) and the Pirates box score per game.
    file.json (keep it in $WORK, never the repo - it names players):
      {"<albumId>": {"us": 88, "them": 65,
                     "players": [{"name": "<Name>", "no": 6, "pts": 31, "ft": 5, "p2": 13, "p3": 0, "pf": 0, "tf": 0}, ...]}}
    ft/p2/p3 are shots MADE (the scorecard shows no attempts). Use gallery short names.
    Checks that each game's player points add up to its score before sending anything."""
    with open(sys.argv[2]) as f:
        games = json.load(f)
    out = {}
    for aid, g in games.items():
        rows = [{"name": r["name"], **{k: int(r.get(k, 0)) for k in STAT_KEYS}} for r in g["players"]]
        total = sum(r["pts"] for r in rows)
        if total != int(g["us"]):
            raise SystemExit(f"{aid}: players add up to {total}, score says {g['us']} - fix the file")
        for r in rows:
            if r["ft"] + 2 * r["p2"] + 3 * r["p3"] != r["pts"]:
                raise SystemExit(f"{aid}: {r['name']} shots don't make {r['pts']} points")
        best = max(r["pts"] for r in rows)
        top = [{"name": r["name"], "pts": r["pts"]} for r in rows if r["pts"] == best and best > 0]
        out[aid] = {"us": int(g["us"]), "them": int(g["them"]), "top": top, "players": rows}
    r = api("setResults", results=out)
    if "set" not in r:   # an old deployment ignores unknown actions and just returns the album list
        raise SystemExit("Apps Script is out of date (no setResults): paste scripts/pirates-gallery.gs and deploy a new version")
    print("games set:", r["set"], "| albums with results:", len(r["results"]))


def cmd_verify():
    d = listing()
    pend = load("pending.json")
    new = set(ids_in("new.txt")) if os.path.exists(p("new.txt")) else set()
    out = {"albums": [], "players": {}}
    for a in d["albums"]:
        n_new = sum(1 for it in a["items"] if it["id"] in new)
        tagged = sum(1 for it in a["items"] if it.get("players"))
        if n_new:
            out["albums"].append({"album": f"{a['date']} {a['title']}", "photos": len(a["items"]),
                                  "new": n_new, "tagged": tagged})
    for a in d["albums"]:
        for it in a["items"]:
            for n in it.get("players", []):
                out["players"][n] = out["players"].get(n, 0) + 1
    out["roster"] = d["roster"]
    out["loose_left_in_root"] = sum(len(a["items"]) for a in d["albums"] if a["id"] == "more")
    save("summary.json", out)
    print(json.dumps(out, indent=1))


def cmd_clean():
    for name in ("photos", "crops", "review", "covers", "top5"):
        shutil.rmtree(p(name), ignore_errors=True)
    for name in ("faces.json", "faces_emb.npy", "refs.npz", "tag_faces.json"):
        if os.path.exists(p(name)):
            os.remove(p(name))
    print("removed photos, face crops, embeddings and references from", W)


if __name__ == "__main__":
    os.makedirs(W, exist_ok=True)
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    fn = globals().get("cmd_" + cmd)
    if not fn:
        sys.exit(__doc__)
    fn()
