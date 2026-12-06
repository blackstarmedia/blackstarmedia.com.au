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
MIN_AREA = 0.15                 # player's body box must cover >= 15% of the photo
MIN_FACE = 40                   # px; smaller faces are crowd/background
BLUR_MIN = 260                  # sharpness below this = blurry -> review folder
SETTLE_MIN = 20                 # newest upload must be this many minutes old (upload finished)
REFS_PER_PLAYER = 30            # tagged photos per player used to build her reference
GAME_GAP_MIN = 25               # a gap this long between shots starts a new game
GAME_MAX_MIN = 80               # ...as does any 8+ min gap once a game has run this long
SMALL_GAME = 40                 # clusters smaller than this merge into the nearest game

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
        json.dump(obj, f, indent=1)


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


def listing():
    d = api()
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
        return dict(f, time=str(t).strip() if t else None)
    except Exception:
        return dict(f, time=None)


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
    pend = load("pending.json")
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


# ---------------------------------------------------------------- 9. match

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


def cmd_match():
    import numpy as np
    from multiprocessing import Pool
    r = np.load(p("refs.npz")); names = [str(n) for n in r["names"]]; C = r["cents"]
    faces = load("faces.json"); emb = np.load(p("faces_emb.npy"))
    todo = set(ids_in("new.txt")) - set(load("blurry.json"))
    hits = defaultdict(list)
    for i, f in enumerate(faces):
        if f["photo"] not in todo or f["size"] < MIN_FACE:
            continue
        d = np.linalg.norm(C - emb[i], axis=1); o = np.sort(d)
        if o[0] < RADIUS and o[1] - o[0] > MARGIN:
            hits[f["photo"]].append((names[int(d.argmin())], f["box"], i))
    with Pool(os.cpu_count() or 4, initializer=_yolo_init) as pool:
        areas = dict(pool.map(_body, [(ph, [b for _, b, _ in h]) for ph, h in hits.items()]))
    tags, faces_used = defaultdict(set), {}
    for ph, h in hits.items():
        for (n, _, i), a in zip(h, areas[ph]):
            if a is not None and a >= MIN_AREA:
                tags[n].add(ph); faces_used.setdefault(f"{n}|{ph}", i)
    save("tags_new.json", {n: sorted(v) for n, v in tags.items()})
    save("tag_faces.json", faces_used)
    print({n: len(v) for n, v in sorted(tags.items())},
          "photos tagged:", len(set().union(*tags.values())) if tags else 0, "of", len(todo))


# ---------------------------------------------------------------- 10. review

def cmd_review():
    import numpy as np
    from PIL import Image, ImageDraw
    os.makedirs(p("review"), exist_ok=True)
    r = np.load(p("refs.npz")); names = [str(n) for n in r["names"]]; C = r["cents"]
    faces = load("faces.json"); emb = np.load(p("faces_emb.npy"))
    tags = load("tags_new.json"); used = load("tag_faces.json")
    pend = load("pending.json")
    meta = {f["id"]: f for f in pend["loose"] + pend["inFolders"]}
    plan = load("plan.json") if os.path.exists(p("plan.json")) else {"moves": []}
    folder = {m["id"]: m["folder"] for m in plan["moves"]}
    index = {}
    for n, ids in tags.items():
        ci = names.index(n)
        rows = sorted((float(np.linalg.norm(emb[used[f"{n}|{ph}"]] - C[ci])), used[f"{n}|{ph}"]) for ph in ids)
        cols, cell = 8, 120
        sheet = Image.new("RGB", (cols * cell, ((len(rows) + cols - 1) // cols) * (cell + 14) + 30), "white")
        dr = ImageDraw.Draw(sheet)
        dr.text((6, 8), f"{n} - {len(rows)} new photos (closest match first)", fill="black")
        index[n] = []
        for k, (dist, i) in enumerate(rows):
            x, y = (k % cols) * cell, 30 + (k // cols) * (cell + 14)
            sheet.paste(Image.open(p("crops", faces[i]["crop"])), (x, y))
            ph = faces[i]["photo"]; nm = meta.get(ph, {}).get("name", ph)
            dr.text((x + 3, y + cell), f"{k + 1}  {nm[:12]}", fill="black")
            index[n].append({"n": k + 1, "photo": ph, "file": nm, "dist": round(dist, 3),
                             "game": folder.get(ph) or meta.get(ph, {}).get("folderName", "")})
        sheet.save(p("review", f"{n}.jpg"), quality=85)
    save("review/index.json", index)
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


# ---------------------------------------------------------------- 12. verify / 13. clean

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
    for name in ("photos", "crops", "review"):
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
