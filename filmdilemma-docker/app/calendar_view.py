"""Kalendern: nya avsnitt i serier man följer, när filmer på bevakningslistan släpps (bio och digitalt),
kommande filmer och serier – och automatisk önskan när en film släpps digitalt."""
import asyncio
import datetime as dt
import json
import logging
import time

from . import db, tmdb_import, webpush

log = logging.getLogger("filmdilemma.calendar")

REGIONS = ("SE", "US", "GB")
REQUEST_FN = None          # main.do_request (sätts av main för att undvika cirkulär import)
_lock = asyncio.Lock()


def _today():
    return dt.date.today().isoformat()


def _get(lid):
    r = db.connect().execute("SELECT data, fetched_at FROM cal_cache WHERE lid=?", (lid,)).fetchone()
    return (json.loads(r["data"]), r["fetched_at"]) if r else (None, 0)


def _ttl(data):
    if not data:
        return 86400
    if data.get("kind") == "tv" and not data.get("episodes"):
        return 3 * 86400
    return 12 * 3600


def _stale(lid):
    data, at = _get(lid)
    return time.time() - at > _ttl(data)


async def _fetch_tv(t, tv_id):
    d = await t.get(f"/tv/{tv_id}", language=tmdb_import.LANGUAGE)
    if not d:
        return {"kind": "tv", "episodes": []}
    eps = []
    nxt = d.get("next_episode_to_air") or {}
    seasons = {s for s in (nxt.get("season_number"),) if s is not None}
    last = d.get("last_episode_to_air") or {}
    if last.get("air_date") and last["air_date"] >= (dt.date.today() - dt.timedelta(days=14)).isoformat():
        seasons.add(last.get("season_number"))
    for sn in sorted(s for s in seasons if s is not None):
        sd = await t.get(f"/tv/{tv_id}/season/{sn}", language=tmdb_import.LANGUAGE)
        for ep in (sd or {}).get("episodes") or []:
            if ep.get("air_date"):
                eps.append({"s": ep.get("season_number"), "e": ep.get("episode_number"), "name": ep.get("name") or "",
                            "date": ep["air_date"]})
    if not eps and nxt.get("air_date"):
        eps.append({"s": nxt.get("season_number"), "e": nxt.get("episode_number"), "name": nxt.get("name") or "",
                    "date": nxt["air_date"]})
    cutoff = (dt.date.today() - dt.timedelta(days=30)).isoformat()
    return {"kind": "tv", "status": d.get("status"), "episodes": [e for e in eps if e["date"] >= cutoff],
            "first_air": d.get("first_air_date"), "poster": d.get("poster_path"), "title": d.get("name")}


async def _fetch_movie(t, mid):
    d = await t.get(f"/movie/{mid}/release_dates")
    dates = {}
    for c in (d or {}).get("results") or []:
        for rd in c.get("release_dates") or []:
            day = (rd.get("release_date") or "")[:10]
            if day:
                dates.setdefault((c.get("iso_3166_1"), rd.get("type")), day)

    def pick(kind):
        for reg in REGIONS:
            if (reg, kind) in dates:
                return dates[(reg, kind)], reg
        found = sorted(v for (reg, k), v in dates.items() if k == kind)
        return (found[0], None) if found else (None, None)
    digital, dreg = pick(4)
    theatrical, treg = pick(3)
    if not theatrical:
        theatrical, treg = pick(2)
    return {"kind": "movie", "digital": digital, "digital_region": dreg, "theatrical": theatrical,
            "theatrical_region": treg}


async def refresh(lids, limit=40, timeout=12):
    """Hämtar kalenderdata för titlarna som saknas eller är gamla. Returnerar när det är klart eller tiden gått ut."""
    todo = [lid for lid in dict.fromkeys(lids) if _stale(lid)][:limit]
    if not todo or not tmdb_import.configured():
        return

    async def one(t, lid):
        try:
            data = await (_fetch_tv(t, lid - db.TV_OFFSET) if lid > db.TV_OFFSET else _fetch_movie(t, lid))
        except (Exception, SystemExit) as ex:  # noqa: BLE001
            log.info("Kalender: kunde inte hämta %s: %s", lid, ex)
            return
        conn = db.connect()
        conn.execute("INSERT OR REPLACE INTO cal_cache(lid, data, fetched_at) VALUES(?,?,?)",
                     (lid, json.dumps(data), int(time.time())))
        conn.commit()

    async def run():
        t = tmdb_import.Tmdb()
        try:
            await asyncio.gather(*(one(t, lid) for lid in todo))
        finally:
            await t.close()
    task = asyncio.ensure_future(run())
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout)
    except asyncio.TimeoutError:
        pass        # resten blir klart i bakgrunden


def _accts(conn, user_id):
    r = conn.execute("SELECT plex_id FROM users WHERE id=?", (user_id,)).fetchone()
    out = [f"u{user_id}"]
    if r and r["plex_id"]:
        out.append(f"p{r['plex_id']}")
    return out


def followed(user_id):
    """(serier, filmer) som användaren följer: bevakningslistan, egna önskningar och serier man tittat på nyligen."""
    conn = db.connect()
    tv, movies = {}, {}
    for r in conn.execute("SELECT movie_id FROM watchlist WHERE user_id=?", (user_id,)):
        (tv if r[0] > db.TV_OFFSET else movies)[r[0]] = "watchlist"
    for r in conn.execute("SELECT movie_id, status FROM requests WHERE user_id=?", (user_id,)):
        if r[0] > db.TV_OFFSET:
            tv.setdefault(r[0], "request")
        elif r["status"] not in ("available",):
            movies.setdefault(r[0], "request")
    accts = _accts(conn, user_id)
    since = int(time.time()) - 150 * 86400
    for r in conn.execute("SELECT DISTINCT lid FROM watch_history WHERE acct IN (%s) AND lid > ? AND viewed_at > ?"
                          % ",".join("?" * len(accts)), (*accts, db.TV_OFFSET, since)):
        tv.setdefault(r[0], "watching")
    for r in conn.execute("SELECT movie_id FROM auto_requests WHERE user_id=?", (user_id,)):
        movies.setdefault(r[0], "auto")
    return tv, movies


def _titles(conn, lids):
    if not lids:
        return {}
    lids = list(lids)
    out = {}
    for i in range(0, len(lids), 500):
        part = lids[i:i + 500]
        for r in conn.execute("SELECT id, title, poster_path, year FROM movies WHERE id IN (%s)" % ",".join("?" * len(part)), part):
            out[r["id"]] = r
    return out


def _in_plex(conn, lids):
    if not lids:
        return set()
    lids = list(lids)
    return {r[0] for r in conn.execute("SELECT tmdb_id FROM plex_library WHERE tmdb_id IN (%s)" % ",".join("?" * len(lids)), lids)}


async def for_user(user_id, days=90):
    tv, movies = followed(user_id)
    await refresh(list(tv) + list(movies))
    conn = db.connect()
    names = _titles(conn, list(tv) + list(movies))
    plex = _in_plex(conn, list(tv) + list(movies))
    auto = {r["movie_id"]: r for r in conn.execute("SELECT * FROM auto_requests WHERE user_id=?", (user_id,))}
    reqs = {r[0]: r["status"] for r in conn.execute("SELECT movie_id, status FROM requests WHERE user_id=?", (user_id,))}
    start = (dt.date.today() - dt.timedelta(days=7)).isoformat()
    end = (dt.date.today() + dt.timedelta(days=days)).isoformat()
    events, waiting = [], []

    def base(lid, why):
        m = names.get(lid)
        return {"id": lid, "title": m["title"] if m else "", "poster": m["poster_path"] if m else None,
                "why": why, "in_plex": lid in plex}
    for lid, why in tv.items():
        data, _ = _get(lid)
        if not data:
            continue
        eps = [e for e in data.get("episodes") or [] if start <= e["date"] <= end]
        # Många avsnitt samma dag (hela säsongen släpps) blir en rad
        by_day = {}
        for e in eps:
            by_day.setdefault(e["date"], []).append(e)
        for day, group in by_day.items():
            ev = base(lid, why)
            ev.update(kind="episode", date=day)
            if len(group) == 1:
                g = group[0]
                ev["label"] = f"S{g['s']}E{g['e']}" + (f" · {g['name']}" if g["name"] and not g["name"].lower().startswith("episode") else "")
                ev["premiere"] = g["e"] == 1
            else:
                ev["label"] = f"S{group[0]['s']}E{group[0]['e']}–E{group[-1]['e']} ({len(group)} avsnitt)"
                ev["premiere"] = group[0]["e"] == 1
            events.append(ev)
    for lid, why in movies.items():
        data, _ = _get(lid)
        if not data:
            continue
        a = auto.get(lid)
        common = {"auto": bool(a and not a["done_at"]), "auto_done": a["result"] if a and a["done_at"] else None,
                  "requested": reqs.get(lid)}
        for kind in ("theatrical", "digital"):
            day = data.get(kind)
            if day and start <= day <= end:
                ev = base(lid, why)
                ev.update(common, kind=kind, date=day, region=data.get(kind + "_region"))
                events.append(ev)
        if not data.get("digital") or data["digital"] > _today():
            if lid not in plex:
                w = base(lid, why)
                w.update(common, digital=data.get("digital"), theatrical=data.get("theatrical"))
                waiting.append(w)
    events.sort(key=lambda e: (e["date"], e["title"]))
    waiting.sort(key=lambda w: (w["digital"] or "9999", w["title"]))
    return {"events": events, "waiting": waiting, "today": _today()}


# ------------------------------------------------------------------ kommande (alla)

async def upcoming():
    raw = db.get_meta("cal_upcoming")
    try:
        cached = json.loads(raw) if raw else None
    except ValueError:
        cached = None
    if cached and time.time() - cached.get("at", 0) < 12 * 3600:
        return cached
    if not tmdb_import.configured():
        return cached or {"movies": [], "tv": [], "at": 0}
    today = dt.date.today()
    t = tmdb_import.Tmdb()
    movies, tv = [], []
    try:
        for page in (1, 2, 3):
            d = await t.get("/movie/upcoming", region="SE", page=page, language=tmdb_import.LANGUAGE)
            for r in (d or {}).get("results") or []:
                if r.get("release_date", "") >= today.isoformat() and not r.get("adult"):
                    movies.append({"tmdb": r["id"], "title": r.get("title"), "date": r["release_date"],
                                   "poster": r.get("poster_path"), "pop": r.get("popularity") or 0})
        for page in (1, 2):
            d = await t.get("/discover/tv", page=page, sort_by="popularity.desc", language=tmdb_import.LANGUAGE,
                            **{"first_air_date.gte": today.isoformat(),
                               "first_air_date.lte": (today + dt.timedelta(days=120)).isoformat(),
                               "with_type": "2|4", "without_genres": "10763,10764,10767"})
            for r in (d or {}).get("results") or []:
                if r.get("first_air_date") and r.get("poster_path"):
                    tv.append({"tmdb": r["id"], "title": r.get("name"), "date": r["first_air_date"],
                               "poster": r.get("poster_path"), "pop": r.get("popularity") or 0})
        # Nya säsonger av populära serier (inte bara helt nya serier)
        d = await t.get("/tv/on_the_air", page=1, language=tmdb_import.LANGUAGE)
        on_air = [r["id"] for r in (d or {}).get("results") or []][:20]
    finally:
        await t.close()
    movies = sorted({m["tmdb"]: m for m in movies}.values(), key=lambda m: (m["date"], -m["pop"]))[:60]
    tv = sorted({s["tmdb"]: s for s in tv}.values(), key=lambda s: (s["date"], -s["pop"]))[:40]
    conn = db.connect()
    have = {r[0] for r in conn.execute("SELECT id FROM movies WHERE id IN (%s)" % ",".join(
        str(x) for x in [m["tmdb"] for m in movies] + [db.TV_OFFSET + s["tmdb"] for s in tv] or [0]))}
    miss_m = [m["tmdb"] for m in movies if m["tmdb"] not in have]
    miss_t = [s["tmdb"] for s in tv if db.TV_OFFSET + s["tmdb"] not in have]
    if miss_m or miss_t:
        from . import bg
        asyncio.ensure_future(bg.run_isolated(tmdb_import.import_titles, miss_m, miss_t))
    out = {"movies": [dict(m, id=m["tmdb"]) for m in movies], "tv": [dict(s, id=db.TV_OFFSET + s["tmdb"]) for s in tv],
           "on_air": [db.TV_OFFSET + i for i in on_air], "at": int(time.time())}
    db.set_meta("cal_upcoming", json.dumps(out))
    return out


# ------------------------------------------------------------------ automatisk önskan

def set_auto(user_id, movie_id, on):
    conn = db.connect()
    if on:
        conn.execute("""INSERT INTO auto_requests(user_id, movie_id, created_at) VALUES(?,?,?)
                        ON CONFLICT(user_id, movie_id) DO UPDATE SET done_at=NULL, result=NULL""",
                     (user_id, movie_id, int(time.time())))
    else:
        conn.execute("DELETE FROM auto_requests WHERE user_id=? AND movie_id=?", (user_id, movie_id))
    conn.commit()


async def run_auto():
    """Önskar filmer vars digitala release har kommit, åt dem som slagit på automatisk önskan."""
    conn = db.connect()
    rows = conn.execute("SELECT * FROM auto_requests WHERE done_at IS NULL").fetchall()
    if not rows:
        return
    await refresh([r["movie_id"] for r in rows], limit=200, timeout=120)
    today = _today()
    for r in rows:
        data, _ = _get(r["movie_id"])
        day = (data or {}).get("digital")
        if not day or day > today:
            continue
        result = None
        if conn.execute("SELECT 1 FROM plex_library WHERE tmdb_id=?", (r["movie_id"],)).fetchone():
            result = "Fanns redan i Plex"
        elif conn.execute("SELECT 1 FROM requests WHERE user_id=? AND movie_id=? AND status != 'failed'",
                          (r["user_id"], r["movie_id"])).fetchone():
            result = "Redan önskad"
        else:
            u = conn.execute("SELECT * FROM users WHERE id=?", (r["user_id"],)).fetchone()
            if not u or u["disabled"] or u["blocked"] or REQUEST_FN is None:
                continue
            try:
                resp = await REQUEST_FN(u, r["movie_id"])
                body = json.loads(resp.body or b"{}")
            except Exception as ex:  # noqa: BLE001
                log.warning("Automatisk önskan misslyckades: %s", ex)
                continue
            if resp.status_code == 429:
                continue           # veckogränsen – försök igen senare
            if resp.status_code >= 400 and resp.status_code != 409:
                result = "Kunde inte önskas: " + str(body.get("detail") or resp.status_code)
            else:
                result = "Önskad automatiskt"
                m = conn.execute("SELECT title FROM movies WHERE id=?", (r["movie_id"],)).fetchone()
                webpush.notify_users_bg([r["user_id"]], f"🎬 {m['title'] if m else 'Filmen'} har släppts",
                                        "Den har önskats åt dig och läggs till i Plex.", f"/movies/{r['movie_id']}",
                                        f"auto-{r['movie_id']}")
        conn.execute("UPDATE auto_requests SET done_at=?, result=? WHERE user_id=? AND movie_id=?",
                     (int(time.time()), result, r["user_id"], r["movie_id"]))
        conn.commit()
        log.info("Automatisk önskan %s/%s: %s", r["user_id"], r["movie_id"], result)


async def loop():
    await asyncio.sleep(180)
    while True:
        try:
            async with _lock:
                await run_auto()
                await upcoming()
        except Exception as ex:  # noqa: BLE001
            log.warning("Kalenderjobbet misslyckades: %s", ex)
        await asyncio.sleep(3 * 3600)
