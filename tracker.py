#!/usr/bin/env python3
"""Roblox Niche Finder: collects public Roblox chart data and works out what is growing.

  python tracker.py            collect one snapshot, then rebuild docs/data.json
  python tracker.py analyze    rebuild docs/data.json from saved snapshots only
  python tracker.py report     print a plain-text brief of the latest results
  python tracker.py --min-gap 50   skip if the last snapshot is under 50 minutes old

Needs only Python 3.9+. No installs, no login, no API key.
"""
import csv, gzip, io, json, math, os, re, statistics as st, sys, time, uuid
import urllib.error, urllib.parse, urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ---------- settings you can change ----------
MAX_TRACKED = 1200        # games refreshed each run
KEEP_TRACKING_DAYS = 10   # keep following a game this long after it leaves the charts
TOP_N = 400               # niche trends use the 400 busiest games each hour
SEARCHES_PER_RUN = 2      # Roblox allows about one search a minute
SNAP_DAYS = 16            # hourly detail kept; older days are saved as daily averages
SURGE_MIN_CCU, SURGE_GROWTH = 300, 0.60      # alert: 300+ players and 60% above normal
NEW_MIN_CCU, NEW_MAX_AGE = 3000, 30          # alert: 3,000+ players within 30 days of creation
EARN_MIN_CCU = 1000       # games this big are compared when asking which niches earn
EARN_NEW_DAYS = 180       # "new earner" on the money tab
FRESH_DAYS = 120          # "new game" when scoring niches
# ---------------------------------------------

ROOT = Path(os.environ.get("TRACKER_ROOT", Path(__file__).resolve().parent))
DATA, SNAPS, DAILY = ROOT / "data", ROOT / "data/snaps", ROOT / "data/daily"
API = os.environ.get("TRACKER_API", "https://apis.roblox.com")
GAMES = os.environ.get("TRACKER_GAMES", "https://games.roblox.com")
THUMBS = os.environ.get("TRACKER_THUMBS", "https://thumbnails.roblox.com")
FAST = float(os.environ.get("TRACKER_SPEED", "1"))   # tests set this to 0
SORTS = ["top-playing-now", "top-trending", "up-and-coming", "top-rated", "most-popular",
         "top-earning", "top-paid-access", "top-revisited", "fun-with-friends"] + [
         "trending-in-" + g for g in ("action", "adventure", "education", "entertainment",
         "obby-and-platformer", "party-and-casual", "puzzle", "roleplay-and-avatar-sim", "rpg",
         "shooter", "shopping", "simulation", "social", "sports-and-racing", "strategy", "survival")]
FIELDS = ["uid", "ccu", "visits", "fav", "up", "down", "charts", "ad"]
warnings = []


def now():
    fake = os.environ.get("TRACKER_NOW")
    return datetime.fromisoformat(fake) if fake else datetime.now(timezone.utc)


def warn(msg):
    print("WARNING:", msg)
    warnings.append(msg)


# ---------- network ----------
_last = {}


def get(url, gap, tries=3, quiet=False):
    """GET JSON, spaced `gap` seconds from the last call of the same kind."""
    kind = url.split("?")[0]
    if "/get-sort" in kind:
        kind = "explore"
    for n in range(tries):
        wait = _last.get(kind, 0) + gap * FAST - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last[kind] = time.monotonic()
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json",
                                                       "User-Agent": "roblox-niche-finder/1.0"})
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code != 429 and e.code < 500:
                if not quiet:
                    print(f"  HTTP {e.code} from {kind}")
                return None
            ra = e.headers.get("Retry-After") or ""
            pause = min(60, int(ra) if ra.isdigit() else 5 * 2 ** n * (3 if e.code == 429 else 1))
        except (urllib.error.URLError, TimeoutError, OSError, ValueError):
            pause = 2 ** n
        if n < tries - 1:
            time.sleep(pause * FAST)
    print(f"  gave up on {kind}")
    return None


def q(**kw):
    return urllib.parse.urlencode(kw)


def batches(seq, n=50):
    seq = list(seq)
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


# ---------- small file helpers ----------
def load_json(name, default):
    p = DATA / name
    return json.loads(p.read_text("utf-8")) if p.exists() else default


def save_json(name, obj):
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / name).write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True), "utf-8")


def write_gz(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(rows)
    path.write_bytes(gzip.compress(buf.getvalue().encode(), mtime=0))


def read_lines(name):
    p = ROOT / name
    if not p.exists():
        return []
    return [l.split("#")[0].strip() for l in p.read_text("utf-8").splitlines() if l.split("#")[0].strip()]


def snap_time(p):
    return datetime.strptime(p.name[:13], "%Y%m%dT%H%M").replace(tzinfo=timezone.utc)


def num(v):
    return int(float(v)) if v not in (None, "") else None


def load_snap(p):
    out = {}
    with gzip.open(p, "rt", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            out[r["uid"]] = {"ccu": num(r["ccu"]) or 0, "visits": num(r["visits"]), "fav": num(r["fav"]),
                             "up": num(r["up"]), "down": num(r["down"]),
                             "charts": dict((c.split(":") + ["0"])[:2] for c in r["charts"].split("|") if c), "ad": r["ad"] == "1"}
    return out


# ---------- collect ----------
def collect():
    t0, ts = now(), now().isoformat(timespec="minutes")
    meta, sid = load_json("games.json", {}), str(uuid.uuid4())
    rows, dead = {}, set()

    def seen(g, chart=None, pos=0):
        uid = str(g.get("universeId") or "")
        if not uid.isdigit() or uid == "0":
            return None
        r = rows.setdefault(uid, {"ccu": 0, "charts": [], "ad": False, "visits": None, "fav": None,
                                  "up": g.get("totalUpVotes"), "down": g.get("totalDownVotes")})
        r["ccu"] = max(r["ccu"], g.get("playerCount") or 0)
        r["ad"] = r["ad"] or bool(g.get("isSponsored"))
        if chart and not any(c.split(":")[0] == chart for c in r["charts"]):
            r["charts"].append(f"{chart}:{pos}")
        m = meta.setdefault(uid, {"first": ts})
        m["last"] = ts
        m.setdefault("n", g.get("name") or "?")
        if g.get("rootPlaceId"):
            m["p"] = g["rootPlaceId"]
        if g.get("genreL1") and not m.get("g1"):
            m["g1"] = g["genreL1"]
        return uid

    # 1. charts
    common = {"sessionId": sid, "device": "computer", "country": "all"}
    first = get(f"{API}/explore-api/v1/get-sorts?{q(**common)}", 1.3) or {}
    ids = list(SORTS)
    for s in first.get("sorts", []):
        if s.get("sortId") and s.get("games") and s["sortId"] not in ids:
            ids.append(s["sortId"])
    ok = 0
    for s in ids:
        res = get(f"{API}/explore-api/v1/get-sort-content?{q(sortId=s, **common)}", 1.3, quiet=True)
        games = (res or {}).get("games") or []
        ok += bool(games)
        for i, g in enumerate(games, 1):
            seen(g, s, i)
    charted = set(rows)
    print(f"Charts: {ok} lists, {len(charted)} different games")
    if not charted:
        sys.exit("Roblox returned no chart data, so nothing was saved. Usually temporary. If it fails "
                 "for a whole day, Roblox has probably changed its chart address.")

    # 2. your keywords
    terms, searches = read_lines("keywords.txt"), load_json("searches.json", {})
    searches = {k: v for k, v in searches.items() if k in terms}
    due = sorted(terms, key=lambda k: searches.get(k, {}).get("t", ""))[:SEARCHES_PER_RUN]
    for term in due:
        res = get(f"{API}/search-api/omni-search?{q(searchQuery=term, sessionId=sid, pageType='all')}", 61)
        if res is None:
            warn(f'Search for "{term}" failed this time')
            continue
        found = []
        for group in res.get("searchResults", []):
            for g in group.get("contents", []):
                if g.get("contentType", "Game") == "Game" and not g.get("isSponsored"):
                    u = seen(g)
                    if u and u not in found:
                        found.append(u)
        searches[term] = {"t": ts, "u": found[:40]}

    # 3. your own watchlist
    watch_ids, resolved = [], load_json("watch.json", {})
    for line in read_lines("watch.txt"):
        m = re.search(r"games/(\d+)", line) or re.search(r"(\d{5,})", line)
        if not m:
            warn(f"Couldn't read this line in watch.txt: {line}")
            continue
        pid = m.group(1)
        if pid not in resolved:
            res = get(f"{API}/universes/v1/places/{pid}/universe", 1.3) or {}
            if not res.get("universeId"):
                warn(f"No Roblox game found for {line}")
                continue
            resolved[pid] = str(res["universeId"])
        watch_ids.append(resolved[pid])
    for u in watch_ids:
        meta.setdefault(u, {"first": ts})["last"] = ts

    # 4. full details for everything we follow
    cutoff = (t0 - timedelta(days=KEEP_TRACKING_DAYS)).isoformat(timespec="minutes")
    order = list(dict.fromkeys(
        watch_ids + sorted(charted, key=lambda u: -rows[u]["ccu"]) +
        sorted((u for u in meta if u not in charted and meta[u]["last"] >= cutoff),
               key=lambda u: (meta[u].get("c0", 0) * -1, u))))[:MAX_TRACKED]
    failed = streak = 0
    for b in batches(order):
        # after three failures in a row, stop asking so the run still finishes and saves
        res = get(f"{GAMES}/v1/games?universeIds={','.join(b)}", 7) if streak < 3 else None
        if res is None:
            failed += len(b)
            streak += 1
            continue
        streak = 0
        got = set()
        for g in res.get("data", []):
            uid = str(g.get("id") or 0)
            if uid == "0":
                continue
            got.add(uid)
            r = rows.setdefault(uid, {"charts": [], "ad": False, "up": None, "down": None})
            r.update(ccu=g.get("playing") or 0, visits=g.get("visits"), fav=g.get("favoritedCount"))
            m = meta.setdefault(uid, {"first": ts, "last": ts})
            m.update(n=g.get("name") or m.get("n", "?"), p=g.get("rootPlaceId") or m.get("p"),
                     c=(g.get("creator") or {}).get("name", ""), cr=(g.get("created") or "")[:10],
                     up=(g.get("updated") or "")[:10], c0=g.get("playing") or 0)
            m["g1"] = g.get("genre_l1") or m.get("g1") or ""
            m["g2"] = g.get("genre_l2") or m.get("g2") or ""
        dead |= set(b) - got
    if failed:
        warn(f"Details missing for {failed} of {len(order)} games this run (Roblox was rate limiting)")
    for b in batches(u for u in order if u in rows and u not in dead):
        for v in (get(f"{GAMES}/v1/games/votes?universeIds={','.join(b)}", .6) or {}).get("data", []):
            if str(v.get("id")) in rows:
                rows[str(v["id"])].update(up=v.get("upVotes"), down=v.get("downVotes"))

    # 5. icons for the busiest games, refreshed monthly
    stale = (t0 - timedelta(days=30)).isoformat(timespec="minutes")
    need = [u for u in sorted(rows, key=lambda u: (u not in watch_ids, -rows[u].get("ccu", 0)))[:500]
            if meta.get(u, {}).get("it", "") < stale][:250]
    for b in batches(need):
        res = get(f"{THUMBS}/v1/games/icons?{q(universeIds=','.join(b), returnPolicy='PlaceHolder', size='150x150', format='Webp', isCircular='false')}", .6)
        for i in (res or {}).get("data", []):
            if i.get("state") == "Completed" and str(i.get("targetId")) in meta:
                meta[str(i["targetId"])].update(i=i["imageUrl"], it=ts)

    # 6. save
    keep = [u for u in rows if u not in dead]
    write_gz(SNAPS / (t0.strftime("%Y%m%dT%H%M") + ".csv.gz"),
             [FIELDS] + [[u, rows[u].get("ccu", 0)] + ["" if rows[u].get(k) is None else rows[u][k]
                          for k in ("visits", "fav", "up", "down")] +
                         ["|".join(rows[u]["charts"]), int(rows[u]["ad"])] for u in sorted(keep, key=int)])
    old = (t0 - timedelta(days=60)).isoformat(timespec="minutes")
    save_json("games.json", {u: m for u, m in meta.items() if m["last"] >= old and u not in dead})
    save_json("searches.json", searches)
    save_json("watch.json", resolved)
    save_json("status.json", {"warnings": warnings, "lists": ok, "watch": watch_ids})
    print(f"Saved {len(keep)} games")


# ---------- niches ----------
STOP = set("""the a an of and or in on to for with your you my me is it be new update updated upd game games
roblox vs at by from the all up out free codes code beta alpha test testing release early access official
v2 v3 v4 2 3 ii x n s t ft no not get got do can this that our we are big super ultimate best only day part
chapter season event dont but them they per every down make untitled hub
how what who why when where will just more some thing something youre im its his her he she was are has have
christmas xmas halloween 2024 2025 2026 2027""".split())

SOLO = {"one", "two", "real", "life", "million"}   # fine in a phrase ("one block"), empty alone


def words(title):
    """Theme words and two-word phrases in a title, ignoring [UPDATE]-style tags."""
    t = re.sub(r"\[[^\]]*\]|\([^)]*\)|【[^】]*】", " ", title.lower()).replace("'", "").replace("’", "")
    toks = [w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith(("ss", "us", "is")) else w
            for w in re.findall(r"[^\W\d_]+", t)]
    one = {w for w in toks if len(w) > 2 and w not in STOP and w not in SOLO}
    two = {f"{a} {b}" for a, b in zip(toks, toks[1:]) if a not in STOP and b not in STOP and min(len(a), len(b)) > 1}
    return one | two


def niches_of(m):
    out = []
    if m.get("g1"):
        out.append(("genre", m["g1"]))
    if m.get("g2") and m["g2"] != m.get("g1"):
        out.append(("subgenre", m["g2"]))
    return out + [("theme", w) for w in words(m.get("n", ""))]


def topn_totals(snap, tags):
    """Players per niche among the TOP_N busiest games, so finding more games can't fake growth."""
    top = sorted(snap, key=lambda u: -snap[u]["ccu"])[:TOP_N]
    tot = Counter()
    for u in top:
        for n in tags.get(u, ()):
            tot[n] += snap[u]["ccu"]
    return tot, sum(snap[u]["ccu"] for u in top)


# ---------- forecast ----------
def fit(days, vals, h_max=7):
    """Damped trend on log values, with weekday pattern once there are 14+ days."""
    y = [math.log(max(v, 1)) for v in vals]
    x0 = days[-1]
    dow = [0.0] * 7
    if len(y) >= 14:
        slope = theil_sen(days, y)
        mid = st.median(v - slope * (d - x0) for d, v in zip(days, y))
        res = defaultdict(list)
        for d, v in zip(days, y):
            res[d % 7].append(v - mid - slope * (d - x0))
        raw = [st.mean(res[i]) if res[i] else 0 for i in range(7)]
        dow = [r - st.mean(raw) for r in raw]
    z = [v - dow[d % 7] for d, v in zip(days, y)]
    slope = max(-.15, min(.15, theil_sen(days[-14:], z[-14:])))
    level, out, step = st.mean(z[-3:]) + slope, [], 0
    for h in range(1, h_max + 1):
        step += slope * .8 ** h
        out.append(math.exp(level + step + dow[(x0 + h) % 7]))
    return out


def naive(days, vals, h_max=7):
    """The simple guess every forecast has to beat: same weekday last week, or the recent average."""
    by = dict(zip(days, vals))
    base = st.mean(vals[-3:])
    return [by.get(days[-1] + h - 7, base) if len(vals) >= 14 else base for h in range(1, h_max + 1)]


def theil_sen(x, y):
    s = [(y[j] - y[i]) / (x[j] - x[i]) for i in range(len(x)) for j in range(i + 1, len(x))]
    return st.median(s) if s else 0.0


def forecast(days, vals):
    if len(vals) < 5:
        return None
    errs = {"trend": defaultdict(list), "simple": defaultdict(list)}
    for cut in range(max(4, len(vals) - 21), len(vals)):
        f = {"trend": fit(days[:cut], vals[:cut]), "simple": naive(days[:cut], vals[:cut])}
        for d, v in zip(days[cut:], vals[cut:]):
            h = d - days[cut - 1]
            if 1 <= h <= 7:
                for k in f:
                    errs[k][h].append(abs(math.log(max(v, 1) / max(f[k][h - 1], 1))))
    mean_err = {k: st.mean([e for l in v.values() for e in l]) for k, v in errs.items()}
    pick = min(mean_err, key=mean_err.get)
    path = (fit if pick == "trend" else naive)(days, vals)
    lo, hi, floor = [], [], .05
    for h in range(1, 8):
        e = sorted(errs[pick].get(h, []))
        if len(e) >= 5:
            floor = max(floor, e[min(len(e) - 1, int(len(e) * .8))])
        else:
            floor = max(floor, mean_err[pick] * 1.6 * math.sqrt(h / 3))
        lo.append(path[h - 1] * math.exp(-floor))
        hi.append(path[h - 1] * math.exp(floor))
    recent, ahead = st.mean(vals[-7:]), st.mean(path)
    change = ahead / max(recent, 1) - 1
    err = math.exp(mean_err[pick]) - 1
    return {"path": [round(v) for v in path], "lo": [round(v) for v in lo], "hi": [round(v) for v in hi],
            "change": round(change, 3), "err": round(err, 3), "method": pick,
            "call": "unclear" if abs(change) <= err else ("up" if change > 0 else "down"),
            "early": len(vals) < 14}


# ---------- analyze ----------
def roll_up(files):
    """Turn each finished day of hourly snapshots into one daily file, then drop old hourly ones."""
    nd, meta = load_json("niche_daily.json", {}), load_json("games.json", {})
    tags = {u: niches_of(m) for u, m in meta.items()}
    today, by_day = now().date().isoformat(), defaultdict(list)
    for p in files:
        by_day[snap_time(p).date().isoformat()].append(p)
    for day, ps in by_day.items():
        out = DAILY / f"{day}.csv.gz"
        if day >= today or out.exists():
            continue
        games, tot, alls = defaultdict(list), defaultdict(float), []
        for p in ps:
            s = load_snap(p)
            for u, r in s.items():
                games[u].append(r)
            t, a = topn_totals(s, tags)
            alls.append(a)
            for k, v in t.items():
                tot[k] += v
        write_gz(out, [["uid", "avg", "peak", "visits", "fav", "n"]] + [
            [u, round(st.mean(r["ccu"] for r in rs)), max(r["ccu"] for r in rs),
             rs[-1]["visits"] or "", rs[-1]["fav"] or "", len(rs)] for u, rs in sorted(games.items(), key=lambda k: int(k[0]))])
        n = len(ps)
        big = {f"{k[0]}|{k[1]}": round(v / n) for k, v in tot.items() if k[0] != "theme" or v / n >= 200}
        nd[day] = {"hours": len({snap_time(p).hour for p in ps}), "all": round(st.mean(alls)), "n": big}
    save_json("niche_daily.json", nd)
    cut = now() - timedelta(days=SNAP_DAYS)
    for p in files:
        if snap_time(p) < cut and (DAILY / f"{snap_time(p).date().isoformat()}.csv.gz").exists():
            p.unlink()
    return nd


def pct_rank(vals):
    s = sorted(vals)
    return [0.5 if len(s) < 2 else (sum(v < x for v in s) + (sum(v == x for v in s) - 1) / 2) / (len(s) - 1) for x in vals]


def analyze():
    files = sorted(SNAPS.glob("*.csv.gz"))
    if not files:
        sys.exit("No snapshots yet. Run: python tracker.py")
    nd = roll_up(files)
    files = sorted(SNAPS.glob("*.csv.gz"))
    meta, status = load_json("games.json", {}), load_json("status.json", {})
    times = [snap_time(p) for p in files]
    snaps = [load_snap(p) for p in files]
    cur, t = snaps[-1], times[-1]
    today = t.date()

    def near(hours, tol):
        i = min(range(len(times)), key=lambda i: abs((t - times[i]).total_seconds() - hours * 3600))
        return i if abs((t - times[i]).total_seconds() / 3600 - hours) <= tol else None

    d1, d7 = near(24, 2), near(168, 3)
    last_day = [i for i, x in enumerate(times) if (t - x).total_seconds() <= 24.5 * 3600]

    def growth(u, i, floor=50):
        if i is None or u not in snaps[i] or snaps[i][u]["ccu"] < floor:
            return None
        return cur[u]["ccu"] / snaps[i][u]["ccu"] - 1

    normal = {}
    for i in (d1, d7):
        g = [x for x in (growth(u, i, 200) for u in cur) if x is not None] if i is not None else []
        normal[i] = st.median(g) if g else 0

    # games
    games = {}
    for u, r in cur.items():
        m = meta.get(u)
        if not m:
            continue
        age = (today - datetime.fromisoformat(m["cr"]).date()).days if m.get("cr") else None
        hist = [snaps[i][u]["ccu"] for i in last_day if u in snaps[i]]
        vday = sess = None
        if d1 is not None and u in snaps[d1] and r["visits"] and snaps[d1][u]["visits"]:
            hrs = (t - times[d1]).total_seconds() / 3600
            vday = round((r["visits"] - snaps[d1][u]["visits"]) * 24 / hrs)
            if vday >= 200 and len(hist) >= 8:
                sess = round(st.mean(hist) * 1440 / vday, 1)
        votes = (r["up"] or 0) + (r["down"] or 0)
        games[u] = {"u": u, "n": m.get("n", "?"), "p": m.get("p"), "c": m.get("c", ""), "g1": m.get("g1", ""),
                    "g2": m.get("g2", ""), "i": m.get("i"), "ccu": r["ccu"], "peak": max(hist or [r["ccu"]]),
                    "v": r["visits"], "vd": vday, "age": age,
                    "vl": round(r["visits"] / max(age, 1)) if r["visits"] and age is not None else None,
                    "like": round(r["up"] / votes, 3) if r["up"] is not None and votes >= 50 else None,
                    "fav": round(1000 * r["fav"] / r["visits"], 1) if r["fav"] is not None and (r["visits"] or 0) >= 1000 else None,
                    "d1": growth(u, d1), "d7": growth(u, d7), "sess": sess, "ad": r["ad"], "ch": list(r["charts"]),
                    "earn": int(r["charts"]["top-earning"]) if "top-earning" in r["charts"] else None}
        for k in ("d1", "d7"):
            if games[u][k] is not None:
                games[u][k] = round(games[u][k], 3)

    # breakouts
    alerts = []
    for u, g in games.items():
        why = []
        if g["d1"] is not None and g["ccu"] >= SURGE_MIN_CCU and (1 + g["d1"]) / (1 + normal[d1]) - 1 >= SURGE_GROWTH:
            why.append("surge")
        if g["age"] is not None and g["age"] <= NEW_MAX_AGE and g["ccu"] >= NEW_MIN_CCU:
            why.append("new")
        if why:
            gain = g["ccu"] - snaps[d1][u]["ccu"] if g["d1"] is not None else None
            alerts.append({"u": u, "why": why, "gain": gain})
    alerts.sort(key=lambda a: -(a["gain"] if a["gain"] is not None else games[a["u"]]["ccu"] / 4))

    money = money_view(games)
    record = track_record(alerts, games, t)

    # niches
    tags = {u: niches_of(m) for u, m in meta.items()}
    groups = defaultdict(list)
    for u in games:
        for n in tags[u]:
            groups[n].append(games[u])

    def share_now(idx):
        tot, al = Counter(), 0
        for i in idx:
            a, b = topn_totals(snaps[i], tags)
            tot.update(a)
            al += b
        return {k: v / al for k, v in tot.items()} if al else {}

    recent = share_now(last_day)
    before7 = share_now([i for i, x in enumerate(times) if 6.98 <= (t - x).total_seconds() / 86400 <= 8.02])
    before1 = share_now([i for i, x in enumerate(times) if 1.02 < (t - x).total_seconds() / 86400 <= 2.02])
    base, span = (before7, 7) if before7 else (before1, 1) if before1 else ({}, 0)
    niches = []
    for (kind, name), gs in groups.items():
        makers = {g["c"] or g["u"] for g in gs}
        total = sum(g["ccu"] for g in gs)
        if len(gs) < 3 or len(makers) < 3 or total < 300:
            continue
        gs.sort(key=lambda g: -g["ccu"])
        key, was = (kind, name), base.get((kind, name))
        niches.append({"k": kind, "n": name, "games": len(gs), "ccu": total, "med": round(st.median(g["ccu"] for g in gs)),
                       "top": round(gs[0]["ccu"] / total, 3),
                       "fresh": round(sum(g["ccu"] for g in gs if g["age"] is not None and g["age"] <= FRESH_DAYS) / total, 3),
                       "newn": sum(1 for g in gs if g["age"] is not None and g["age"] <= FRESH_DAYS),
                       "mom": round(recent.get(key, 0) / was - 1, 3) if was and was > .0005 else None,
                       "ex": [g["u"] for g in gs[:5]]})
    # a phrase that is just one word's games again adds nothing: "tower defense" beats "defense"
    sig = {}
    for n in sorted((n for n in niches if n["k"] == "theme"), key=lambda n: -len(n["n"].split())):
        ids = tuple(sorted(g["u"] for g in groups[("theme", n["n"])]))
        sig.setdefault(ids, n["n"])
        n["dup"] = sig[ids] != n["n"]
    niches = [n for n in niches if not n.pop("dup", False)]
    for kind in ("genre", "subgenre", "theme"):
        ns = [n for n in niches if n["k"] == kind]
        moms = [n["mom"] for n in ns if n["mom"] is not None]
        mid = st.median(moms) if moms else None
        parts = [pct_rank([n["med"] for n in ns]), pct_rank([-n["top"] for n in ns]), pct_rank([n["fresh"] for n in ns])]
        if moms:
            parts.append(pct_rank([n["mom"] if n["mom"] is not None else mid for n in ns]))
        for i, n in enumerate(ns):
            n["parts"] = [round(100 * p[i]) for p in parts]
            raw = st.mean(n["parts"])
            n["score"] = round(50 + (raw - 50) * min(1, n["games"] / 8))
    niches.sort(key=lambda n: (-n["score"], -n["ccu"]))

    # forecasts
    good = sorted(d for d, v in nd.items() if v["hours"] >= 8)[-56:]
    fc = []
    if good:
        ords = [datetime.fromisoformat(d).toordinal() for d in good]
        pool = Counter()
        for d in good[-7:]:
            pool.update(nd[d]["n"])
        names = [k for k in pool if k.startswith("genre|")] + \
                [k for k, _ in pool.most_common() if k.startswith("subgenre|")][:25] + \
                [k for k, _ in pool.most_common() if k.startswith("theme|") and any(n["k"] == "theme" and n["n"] == k[6:] for n in niches)][:40]
        for k in ["all"] + names:
            pts = [(o, nd[d]["all"] if k == "all" else nd[d]["n"].get(k, 0)) for o, d in zip(ords, good)]
            if k != "all":
                while pts and not pts[0][1]:
                    pts.pop(0)
            vals = [p[1] for p in pts]
            if len(vals) < 5 or st.mean(vals[-7:]) < 200:
                continue
            f = forecast([p[0] for p in pts], vals)
            kind, _, name = k.partition("|")
            f.update(k=kind, n=name or "Top 400 games", days=[datetime.fromordinal(p[0]).date().isoformat() for p in pts][-28:], hist=vals[-28:])
            fc.append(f)
        fc.sort(key=lambda f: (f["k"] != "all", f["call"] == "unclear", -f["change"]))

    def spark(u):
        return [[int(times[i].timestamp()), snaps[i][u]["ccu"]] for i in range(len(times))
                if (t - times[i]).days < 7 and u in snaps[i]]

    searches = []
    for term, s in load_json("searches.json", {}).items():
        us = sorted((u for u in s["u"] if u in games), key=lambda u: -games[u]["ccu"])
        tot = sum(games[u]["ccu"] for u in us)
        searches.append({"q": term, "t": s["t"], "ccu": tot, "games": us[:15], "found": len(s["u"]),
                         "alive": sum(games[u]["ccu"] >= 10 for u in us),
                         "top": round(games[us[0]]["ccu"] / tot, 3) if tot else None,
                         "newn": sum(1 for u in us if games[u]["age"] is not None and games[u]["age"] <= FRESH_DAYS)})
    watch = [u for u in status.get("watch", []) if u in games]
    show = set(sorted(games, key=lambda u: -games[u]["ccu"])[:600]) | set(watch) | {a["u"] for a in alerts}
    show |= {u for k in ("new", "small") for u in money[k]} | {u for n in money["niches"] for u in n["ex"]}
    show |= {u for n in niches for u in n["ex"]} | {u for s in searches for u in s["games"]}
    out = {"updated": t.isoformat(), "snaps": len(files), "since": min(list(nd) + [times[0].date().isoformat()]),
           "gooddays": len(good), "tracked": len(cur), "warnings": status.get("warnings", []),
           "has24h": d1 is not None, "has7d": d7 is not None, "momspan": span,
           "games": sorted((games[u] for u in show), key=lambda g: -g["ccu"]), "alerts": alerts[:60],
           "niches": [n for n in niches if n["k"] != "theme"] + [n for n in niches if n["k"] == "theme"][:120],
           "forecasts": fc, "money": money, "record": record, "searches": searches, "watch": watch,
           "sparks": {u: spark(u) for u in set(watch) | {a["u"] for a in alerts[:60]}},
           "rules": {"surge": [SURGE_MIN_CCU, SURGE_GROWTH], "new": [NEW_MIN_CCU, NEW_MAX_AGE], "fresh": FRESH_DAYS, "topn": TOP_N}}
    if "--sample" in sys.argv:
        out["sample"] = True
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs/data.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), "utf-8")
    write_alerts(alerts, games, first_run=not (DATA / "alerted.json").exists())
    print(f"Dashboard data rebuilt: {len(niches)} niches, {len(alerts)} breakouts, {len(fc)} forecasts")


def money_view(games):
    """Who is on Roblox's Top Earning chart, and which niches get there most often.
    Roblox publishes the chart but no amounts, so nothing here is a revenue figure."""
    earners = {u for u, g in games.items() if g["earn"] is not None}
    pool = [u for u, g in games.items() if g["ccu"] >= EARN_MIN_CCU]
    if not earners or not pool:
        return {"on": 0, "pool": 0, "base": 0, "niches": [], "new": [], "small": []}
    base = sum(u in earners for u in pool) / len(pool)
    by = defaultdict(list)
    for u in pool:
        by[games[u]["g2"] or games[u]["g1"] or "Unlabelled"].append(u)
    out = []
    for name, us in by.items():
        hit = sorted((u for u in us if u in earners), key=lambda u: games[u]["ccu"])
        if len(us) < 4 or not hit or name == "Unlabelled":
            continue
        out.append({"n": name, "hit": len(hit), "of": len(us), "rate": round(len(hit) / len(us), 3),
                    # pulled toward the average so 1 out of 4 doesn't beat 8 out of 20
                    "adj": round((len(hit) + 6 * base) / (len(us) + 6), 3),
                    "newn": sum(1 for u in hit if games[u]["age"] is not None and games[u]["age"] <= EARN_NEW_DAYS),
                    "low": games[hit[0]]["ccu"], "ex": hit[:6]})
    out.sort(key=lambda n: -n["adj"])
    size = lambda u: games[u]["ccu"]
    return {"on": len(earners), "pool": len(pool), "base": round(base, 3), "niches": out,
            "new": sorted((u for u in earners if games[u]["age"] is not None and games[u]["age"] <= EARN_NEW_DAYS), key=lambda u: games[u]["age"]),
            "small": sorted(earners, key=size)[:20]}


def track_record(alerts, games, t):
    """Log every breakout the first time it is flagged, then grade it a week later."""
    calls = load_json("calls.json", {})
    for a in alerts:
        g = games[a["u"]]
        calls.setdefault(a["u"], {"t": t.isoformat(), "ccu": g["ccu"], "why": a["why"][0], "n": g["n"]})
    for u, c in calls.items():
        age = (t - datetime.fromisoformat(c["t"])).total_seconds() / 86400
        if "after" in c or age < 6.98:
            continue
        if u in games:
            c["after"] = games[u]["ccu"]      # same weekday and hour, or close to it
        elif age > 9:
            c["after"] = 0
    save_json("calls.json", calls)
    res = {}
    for why in ("surge", "new"):
        done = [c for c in calls.values() if c["why"] == why and "after" in c]
        res[why] = {"open": sum(1 for c in calls.values() if c["why"] == why and "after" not in c), "done": len(done),
                    "grew": sum(c["after"] > c["ccu"] * 1.1 for c in done), "fell": sum(c["after"] < c["ccu"] * .5 for c in done)}
    return res


def report():
    d = json.loads((ROOT / "docs/data.json").read_text("utf-8"))
    G, m = {g["u"]: g for g in d["games"]}, d["money"]
    pct = lambda v: "n/a" if v is None else f"{v:+.0%}"
    def line(u):
        g = G[u]
        return (f"  {g['n']} | {g['g2'] or g['g1']} | {g['ccu']:,} playing | 24h {pct(g['d1'])} | 7d {pct(g['d7'])} | "
                f"{g['age']} days old | likes {pct(g['like']).strip('+')} | visit {g['sess'] or 'n/a'} min | "
                f"{'EARNER' if g['earn'] is not None else 'not on earning chart'} | by {g['c']} | roblox.com/games/{g['p']}")
    print(f"UPDATED {d['updated']} | snapshots {d['snaps']} | full days {d['gooddays']} | since {d['since']} | games {d['tracked']}")
    print("WARNINGS", d["warnings"] or "none")
    print("TRACK RECORD (flagged games, checked 7 days later):", json.dumps(d["record"]))
    print(f"\nNICHES THAT EARN ({m['on']} games on Top Earning; average {m['base']:.0%} of games with {EARN_MIN_CCU:,}+ players)")
    for n in m["niches"][:20]:
        print(f"  {n['n']}: {n['hit']} of {n['of']} earn, {n['newn']} of them new, smallest earner {n['low']:,} playing")
    for title, us in (("NEW GAMES ALREADY EARNING", m["new"][:30]), ("EARNING WITH FEWEST PLAYERS", m["small"]),
                      ("BREAKOUTS", [a["u"] for a in d["alerts"][:25]]), ("WATCHLIST", d["watch"])):
        print("\n" + title)
        for u in us:
            print(line(u))
    print("\nNICHE SCORES")
    for kind, k in (("genre", 10), ("subgenre", 20), ("theme", 25)):
        for n in [n for n in d["niches"] if n["k"] == kind][:k]:
            print(f"  {kind} {n['n']}: score {n['score']}, {n['games']} games, {n['ccu']:,} playing, typical {n['med']:,}, "
                  f"leader {n['top']:.0%}, share growth {pct(n['mom'])}")
    print("\nFORECASTS (only those with a direction)")
    for f in d["forecasts"]:
        if f["call"] != "unclear":
            print(f"  {f['k']} {f['n']}: {f['call']} {f['change']:+.0%}, usually off by {f['err']:.0%}{', EARLY DATA' if f['early'] else ''}")
    print("\nSEARCHES")
    for q_ in d["searches"]:
        print(f"  {q_['q']}: {q_['ccu']:,} playing, top: " + ", ".join(f"{G[u]['n']} ({G[u]['ccu']:,})" for u in q_["games"][:6]))


def write_alerts(alerts, games, first_run):
    """Write alerts.md only when something new shows up. The workflow posts it as a GitHub issue."""
    done, t = load_json("alerted.json", {}), now()
    keep = (t - timedelta(days=14)).isoformat()
    done = {u: v for u, v in done.items() if v >= keep}
    fresh = [a for a in alerts if a["u"] not in done]
    f = ROOT / "alerts.md"
    f.unlink(missing_ok=True)
    if fresh and not first_run:
        L = []
        for a in fresh[:10]:
            g = games[a["u"]]
            name = re.sub(r"([\\`*_\[\]<>@#|])", r"\\\1", g["n"]).replace("\\@", "@\u200b")
            bits = [f"{g['ccu']:,} playing"]
            if g["d1"] is not None:
                bits.append(f"{g['d1']:+.0%} in 24h")
            if g["age"] is not None:
                bits.append(f"{g['age']} days old")
            bits += [g["g2"] or g["g1"]] if g["g2"] or g["g1"] else []
            bits += ["running ads"] if g["ad"] else []
            L.append(f"- [{name}](https://www.roblox.com/games/{g['p']}): {', '.join(bits)}")
        f.write_text("New breakout games\n\n" + "\n".join(L) + "\n", "utf-8")
    done.update({a["u"]: t.isoformat() for a in fresh})
    save_json("alerted.json", done)


if __name__ == "__main__":
    if "analyze" not in sys.argv and "report" not in sys.argv:
        if "--min-gap" in sys.argv:
            gap, fs = float(sys.argv[sys.argv.index("--min-gap") + 1]), sorted(SNAPS.glob("*.csv.gz"))
            if fs and (now() - snap_time(fs[-1])).total_seconds() < gap * 60:
                print("Recent snapshot exists, nothing to do")
                sys.exit(0)
        collect()
    analyze()
    if "report" in sys.argv:
        report()
