"""Tittarstatistik: historik från Plex (alla servrar) och uppspelningar på sidan, samt sammanställningar
för "Ditt filmår" (per användare) och adminens statistikflik.

Historiken sparas i watch_history med ett konto-id (acct):
  "p<plex-id>"  – uppspelning i Plex (från serverns historik, oavsett var man tittade)
  "u<användar-id>" – uppspelning på sidan som sparats här (e-postkonton och andra som spelar med serverns konto)
"""
import datetime
import logging
import time
from collections import Counter, defaultdict

import httpx

from . import config, db, plex

log = logging.getLogger("stats")
PAGE = 500
EPISODE_MS = 45 * 60 * 1000          # gissad längd när Plex inte vet
MOVIE_MS = 110 * 60 * 1000
WEEKDAYS = ["måndag", "tisdag", "onsdag", "torsdag", "fredag", "lördag", "söndag"]
MONTHS = ["jan", "feb", "mar", "apr", "maj", "jun", "jul", "aug", "sep", "okt", "nov", "dec"]


def _tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(config.TZ)
    except Exception:  # noqa: BLE001
        return datetime.timezone.utc


def _local(ts):
    return datetime.datetime.fromtimestamp(int(ts), _tz())


# ---------- Insamling ----------

def record_site_play(user_id, rating_key):
    """Någon startade en uppspelning på sidan (används för "spelat på sidan")."""
    try:
        conn = db.connect()
        conn.execute("INSERT INTO site_plays(user_id, rating_key, at) VALUES(?,?,?)",
                     (user_id, str(rating_key), int(time.time())))
        conn.commit()
    except Exception as e:  # noqa: BLE001
        log.info("Kunde inte spara uppspelning: %s", e)


def record_local_watched(conn, user_id, rk, meta_info):
    """Ett e-postkonto (eller ett konto som spelar med serverns behörighet) har sett klart en film/ett avsnitt."""
    show = meta_info.get("show_key") or None
    item = conn.execute("SELECT title, tmdb_id FROM plex_items WHERE rating_key=?", (show or rk,)).fetchone()
    title = meta_info.get("title") or (item["title"] if item else None) or "?"
    show_title = item["title"] if (show and item) else None
    if show and title.startswith((show_title or "\0") + " – "):
        title = title[len(show_title) + 3:]
    conn.execute("""INSERT OR IGNORE INTO watch_history(acct, rating_key, kind, title, show_key, show_title, lid,
                    viewed_at, duration_ms, source) VALUES(?,?,?,?,?,?,?,?,?,'site')""",
                 (f"u{user_id}", rk, "episode" if show else "movie", title[:200], show, show_title,
                  item["tmdb_id"] if item else None, int(time.time()), int(meta_info.get("duration") or 0)))


async def _owner_plex_id(c, srv):
    key = f"owner_plex_id{('_' + srv.prefix.rstrip(':')) if srv.prefix else ''}"
    v = db.get_meta(key)
    if v:
        return int(v)
    r = await c.get(f"{plex.PLEX_TV}/user", headers=plex._headers(srv.token))
    r.raise_for_status()
    oid = int(r.json()["id"])
    db.set_meta(key, oid)
    return oid


def _key_rk(k):
    """"/library/metadata/123" -> "123"."""
    k = str(k or "").rstrip("/")
    return k.rsplit("/", 1)[-1] if k else None


async def _durations(c, srv, raw_keys):
    """Längd (ms) per titel-id (utan prefix), från cachen eller Plex i omgångar."""
    conn = db.connect()
    out, need = {}, []
    for k in set(raw_keys):
        row = conn.execute("SELECT duration FROM plex_durations WHERE rating_key=?", (srv.key(k),)).fetchone()
        if row:
            out[k] = row[0]
        else:
            need.append(k)
    for i in range(0, len(need), 50):
        chunk = need[i:i + 50]
        try:
            r = await c.get(f"{srv.url}/library/metadata/{','.join(chunk)}", headers=plex._headers(srv.token))
            items = r.json().get("MediaContainer", {}).get("Metadata", []) if r.status_code == 200 else []
        except (httpx.HTTPError, ValueError):
            items = []
        for it in items:
            if it.get("duration"):
                out[str(it["ratingKey"])] = int(it["duration"])
    with conn:
        conn.executemany("INSERT OR REPLACE INTO plex_durations(rating_key, duration) VALUES(?,?)",
                         [(srv.key(k), out[k]) for k in need if k in out])
    return out


async def sync_history(full=False):
    """Hämtar nya poster ur Plex-servrarnas tittarhistorik (med serverns token, alla konton)."""
    if not plex.configured():
        return 0
    conn = db.connect()
    added = 0
    all_ok = True
    async with plex._lan_client() as c:
        for srv in plex.servers():
            mk = f"hist_sync{('_' + srv.prefix.rstrip(':')) if srv.prefix else ''}"
            last = 0 if full else int(db.get_meta(mk) or 0)
            try:
                owner = await _owner_plex_id(c, srv)
            except Exception as e:  # noqa: BLE001
                log.info("Historik: %s – ägarkontot kunde inte läsas: %s", srv.name, e)
                all_ok = False
                continue
            rows, newest, start = [], last, 0
            try:
                while True:
                    r = await c.get(f"{srv.url}/status/sessions/history/all",
                                    params={"sort": "viewedAt:desc", "X-Plex-Container-Start": start,
                                            "X-Plex-Container-Size": PAGE},
                                    headers=plex._headers(srv.token))
                    r.raise_for_status()
                    items = r.json().get("MediaContainer", {}).get("Metadata", []) or []
                    stop = False
                    for it in items:
                        va = int(it.get("viewedAt") or 0)
                        if va <= last - 86400:        # en dags överlapp: poster kan komma in sent
                            stop = True
                            break
                        if it.get("type") not in ("movie", "episode"):
                            continue
                        newest = max(newest, va)
                        rows.append(it)
                    if stop or len(items) < PAGE:
                        break
                    start += PAGE
            except (httpx.HTTPError, ValueError) as e:
                log.info("Historik: %s svarade inte: %s", srv.name, e)
                all_ok = False
                continue
            if not rows:
                continue
            raw_keys = [str(it.get("ratingKey") or _key_rk(it.get("key")) or "") for it in rows]
            durs = await _durations(c, srv, [k for k in raw_keys if k])
            lids = {r["rating_key"]: r["tmdb_id"] for r in conn.execute(
                "SELECT rating_key, tmdb_id FROM plex_items WHERE tmdb_id IS NOT NULL")}
            data = []
            for it, raw in zip(rows, raw_keys):
                if not raw:
                    continue
                acc = int(it.get("accountID") or 0)
                pid = owner if acc == 1 else acc
                if not pid:
                    continue
                ep = it.get("type") == "episode"
                show_raw = _key_rk(it.get("grandparentKey")) or it.get("grandparentRatingKey")
                show = srv.key(str(show_raw)) if ep and show_raw else None
                rk = srv.key(raw)
                data.append((f"p{pid}", rk, "episode" if ep else "movie", (it.get("title") or "?")[:200], show,
                             (it.get("grandparentTitle") or None) if ep else None, lids.get(show if ep else rk),
                             int(it.get("viewedAt") or 0), durs.get(raw) or (EPISODE_MS if ep else MOVIE_MS)))
            with conn:
                before = conn.total_changes
                conn.executemany("""INSERT OR IGNORE INTO watch_history(acct, rating_key, kind, title, show_key,
                    show_title, lid, viewed_at, duration_ms, source) VALUES(?,?,?,?,?,?,?,?,?,'plex')""", data)
                added += conn.total_changes - before
            db.set_meta(mk, newest)
        # Titlar som kopplats till TMDB efter att de setts
        with conn:
            conn.execute("""UPDATE watch_history SET lid=(SELECT tmdb_id FROM plex_items p
                            WHERE p.rating_key=COALESCE(watch_history.show_key, watch_history.rating_key)
                            AND p.tmdb_id IS NOT NULL LIMIT 1) WHERE lid IS NULL""")
    if all_ok:
        db.set_meta("hist_ok_at", str(int(time.time())))   # Library lifecycle kräver färsk historik från alla servrar
    if added:
        log.info("Tittarhistorik: %d nya poster", added)
    try:
        from . import activity
        activity.enrich(conn)
    except Exception as e:  # noqa: BLE001
        log.info("Kunde inte koppla plattform/strömtyp till historiken: %s", e)
    return added


# ---------- Sammanställning ----------

def _acct_map(conn):
    """konto-id -> användar-id"""
    m = {}
    for r in conn.execute("SELECT id, plex_id FROM users"):
        m[f"u{r['id']}"] = r["id"]
        if r["plex_id"]:
            m[f"p{r['plex_id']}"] = r["id"]
    return m


def _history(conn, since=0, until=None, user_id=None):
    amap = _acct_map(conn)
    until = until or 2 ** 40
    accts = None
    if user_id is not None:
        accts = [a for a, u in amap.items() if u == user_id]
        if not accts:
            return []
    q = "SELECT * FROM watch_history WHERE viewed_at>=? AND viewed_at<?"
    args = [since, until]
    if accts is not None:
        q += f" AND acct IN ({','.join('?' * len(accts))})"
        args += accts
    out = []
    for r in conn.execute(q + " ORDER BY viewed_at", args):
        d = dict(r)
        d["user_id"] = amap.get(r["acct"])
        if d["user_id"] is not None:
            out.append(d)
    return out


def _year_bounds(year):
    tz = _tz()
    a = datetime.datetime(year, 1, 1, tzinfo=tz).timestamp()
    b = datetime.datetime(year + 1, 1, 1, tzinfo=tz).timestamp()
    return int(a), int(b)


def _movies(conn, lids):
    lids = [x for x in set(lids) if x]
    out = {}
    for i in range(0, len(lids), 500):
        ch = lids[i:i + 500]
        for r in conn.execute(f"SELECT id, title, year, poster_path, genres FROM movies WHERE id IN "
                              f"({','.join('?' * len(ch))})", ch):
            out[r["id"]] = r
    return out


def _poster(m, size="w342"):
    from .serializers import poster_url
    return poster_url(m["poster_path"], size) if m and m["poster_path"] else None


def _hours(ms):
    return round(ms / 3_600_000, 1)


def user_stats(user_id, year=None):
    """Statistik för en användare: year=None -> hela tiden."""
    conn = db.connect()
    all_rows = _history(conn, user_id=user_id)
    years = sorted({_local(r["viewed_at"]).year for r in all_rows}, reverse=True)
    if year:
        a, b = _year_bounds(year)
        rows = [r for r in all_rows if a <= r["viewed_at"] < b]
    else:
        rows = all_rows
    movies = _movies(conn, [r["lid"] for r in rows])
    total_ms = sum(r["duration_ms"] or 0 for r in rows)
    mrows = [r for r in rows if r["kind"] == "movie"]
    erows = [r for r in rows if r["kind"] == "episode"]

    # Per månad (timmar), eller per år för hela tiden
    if year:
        buckets = [0] * 12
        for r in rows:
            buckets[_local(r["viewed_at"]).month - 1] += r["duration_ms"] or 0
        series = [{"label": MONTHS[i], "hours": _hours(v)} for i, v in enumerate(buckets)]
    else:
        per = defaultdict(int)
        for r in rows:
            per[_local(r["viewed_at"]).year] += r["duration_ms"] or 0
        series = [{"label": str(y), "hours": _hours(per[y])} for y in sorted(per)]

    # Veckodag × timme
    heat = [[0] * 24 for _ in range(7)]
    days = Counter()
    for r in rows:
        t = _local(r["viewed_at"])
        heat[t.weekday()][t.hour] += 1
        if t.hour >= 17 or t.hour < 4:
            days[(t - datetime.timedelta(hours=4)).weekday()] += 1
    fav = days.most_common(1)
    fav_hour = None
    if rows:
        hours = Counter(_local(r["viewed_at"]).hour for r in rows)
        fav_hour = hours.most_common(1)[0][0]

    # Genrer (filmer och serier; serier räknas en gång per avsnitt men vägs ner)
    genres = Counter()
    for r in rows:
        m = movies.get(r["lid"])
        if m:
            for g in db.jl(m["genres"]):
                genres[g] += 1 if r["kind"] == "movie" else 0.25
    gtotal = sum(genres.values()) or 1
    genre_list = [{"name": g, "share": round(100 * v / gtotal)} for g, v in genres.most_common(6)]

    def card(lid, fallback, extra):
        m = movies.get(lid)
        return {"title": (m["title"] if m else fallback), "year": m["year"] if m else None, "poster": _poster(m),
                "url": f"/movies/{lid}" if m else None, **extra}

    top_m = Counter()
    mtitle = {}
    for r in mrows:
        k = r["lid"] or r["title"]
        top_m[k] += 1
        mtitle[k] = r
    top_movies = [card(r["lid"], r["title"], {"plays": n}) for k, n in top_m.most_common(8) for r in [mtitle[k]]]

    shows = defaultdict(lambda: {"eps": 0, "ms": 0, "row": None})
    for r in erows:
        k = r["lid"] or r["show_title"] or r["show_key"]      # samma serie på två servrar räknas en gång
        s = shows[k]
        s["eps"] += 1
        s["ms"] += r["duration_ms"] or 0
        s["row"] = r
    top_shows = [card(s["row"]["lid"], s["row"]["show_title"] or "?", {"episodes": s["eps"], "hours": _hours(s["ms"])})
                 for s in sorted(shows.values(), key=lambda s: -s["ms"])[:8]]

    # Längsta maraton: flest avsnitt av samma serie på en kväll (dygnet byts kl. 04)
    mar = Counter()
    mar_row = {}
    for r in erows:
        d = (_local(r["viewed_at"]) - datetime.timedelta(hours=4)).date()
        k = (r["lid"] or r["show_title"] or r["show_key"], d)
        mar[k] += 1
        mar_row[k] = r
    marathon = None
    if mar:
        (k, n), = mar.most_common(1)
        if n >= 2:
            m = movies.get(mar_row[k]["lid"])
            marathon = {"show": m["title"] if m else mar_row[k]["show_title"], "episodes": n, "date": k[1].isoformat()}

    # Äldsta och nyaste film
    yrs = [(movies[r["lid"]]["year"], movies[r["lid"]]["title"]) for r in mrows
           if r["lid"] in movies and movies[r["lid"]]["year"]]
    oldest = min(yrs) if yrs else None

    # Betyg som satts under perioden
    q = "SELECT r.rating, m.id, m.title, m.year, m.poster_path FROM ratings r JOIN movies m ON m.id=r.movie_id WHERE r.user_id=?"
    args = [user_id]
    if year:
        q += " AND CAST(strftime('%Y', r.created_at) AS INTEGER)=?"
        args.append(year)
    rated = conn.execute(q + " ORDER BY r.rating DESC, r.created_at DESC", args).fetchall()
    ratings = {"count": len(rated), "avg": round(sum(r["rating"] for r in rated) / len(rated), 1) if rated else None,
               "best": [{"title": r["title"], "year": r["year"], "rating": r["rating"], "poster": _poster(r),
                         "url": f"/movies/{r['id']}"} for r in rated[:5]]}

    # Jämfört med andra (timmar under perioden)
    rank = None
    if rows:
        a, b = _year_bounds(year) if year else (0, None)
        per_user = defaultdict(int)
        for r in _history(conn, a, b):
            per_user[r["user_id"]] += r["duration_ms"] or 0
        if len(per_user) >= 3:
            mine = per_user.get(user_id, 0)
            below = sum(1 for u, v in per_user.items() if u != user_id and v < mine)
            rank = {"beat_pct": round(100 * below / (len(per_user) - 1)), "of": len(per_user)}

    first = rows[0] if rows else None
    return {
        "year": year, "years": years,
        "totals": {"hours": _hours(total_ms), "movies": len({r["lid"] or r["title"] for r in mrows}),
                   "movie_plays": len(mrows), "episodes": len(erows), "shows": len(shows),
                   "days": len({_local(r["viewed_at"]).date() for r in rows})},
        "series": series, "heat": heat,
        "fav_day": WEEKDAYS[fav[0][0]] if fav else None, "fav_hour": fav_hour,
        "genres": genre_list, "top_movies": top_movies, "top_shows": top_shows,
        "marathon": marathon, "oldest": {"year": oldest[0], "title": oldest[1]} if oldest else None,
        "first": {"title": first["show_title"] or first["title"], "at": first["viewed_at"]} if first else None,
        "ratings": ratings, "rank": rank,
    }


def _day_start(d):
    return int(datetime.datetime(d.year, d.month, d.day, tzinfo=_tz()).timestamp())


def _range(conn, period, start=None, end=None):
    """(since, until, sista dagen, första tittningen, första dagen, i dag) för en period."""
    now = int(time.time())
    first_ts = conn.execute("SELECT MIN(viewed_at) FROM watch_history").fetchone()[0]
    today = _local(now).date()
    first_day = _local(first_ts).date() if first_ts else today
    until = None
    if period == "custom":
        a = max(first_day, min(start or first_day, today))
        b = max(a, min(end or today, today))
        since, until = _day_start(a), _day_start(b + datetime.timedelta(days=1))
        last_day = b
    elif period == "year":
        since = _year_bounds(_local(now).year)[0]
        last_day = today
    elif period == "all":
        since, last_day = _day_start(first_day), today
    else:
        since = now - int(period) * 86400
        last_day = today
    return since, until, last_day, first_ts, first_day, today


def admin_stats(period, start=None, end=None):
    """Adminens översikt. period: "7", "30", "year" eller "custom" (start/end: datum, båda dagarna med)."""
    conn = db.connect()
    now = int(time.time())
    since, until, last_day, first_ts, first_day, today = _range(conn, period, start, end)
    days = max(1, (last_day - _local(since).date()).days + 1)
    rows = _history(conn, since, until)
    users = {r["id"]: r for r in conn.execute("SELECT id, username, auth, plex_id FROM users")}

    # Spelat på sidan: egna poster, eller Plex-poster där samma person startade samma titel här strax innan
    plays = defaultdict(list)
    for p in conn.execute("SELECT user_id, rating_key, at FROM site_plays WHERE at>=?", (since - 86400,)):
        plays[(p["user_id"], p["rating_key"])].append(p["at"])
    on_site = 0
    for r in rows:
        if r["source"] == "site" or any(r["viewed_at"] - 6 * 3600 <= t <= r["viewed_at"] + 60
                                        for t in plays.get((r["user_id"], r["rating_key"]), ())):
            r["_site"] = True
            on_site += 1

    tz_today = last_day
    per = {}
    for r in rows:
        u = per.setdefault(r["user_id"], {"ms": 0, "movies": 0, "episodes": 0, "last": 0, "site": 0,
                                          "daily": [0] * days})
        u["ms"] += r["duration_ms"] or 0
        u["movies" if r["kind"] == "movie" else "episodes"] += 1
        u["last"] = max(u["last"], r["viewed_at"])
        u["site"] += 1 if r.get("_site") else 0
        idx = len(u["daily"]) - 1 - (tz_today - _local(r["viewed_at"]).date()).days
        if 0 <= idx < len(u["daily"]):
            u["daily"][idx] += round((r["duration_ms"] or 0) / 60000)
    user_rows = []
    for uid, u in sorted(per.items(), key=lambda kv: -kv[1]["ms"]):
        x = users.get(uid)
        daily = u["daily"]
        if len(daily) > 60:                     # vecko- (eller längre) summor för långa perioder
            step = 7 if len(daily) <= 420 else -(-len(daily) // 60)
            daily = [sum(daily[i:i + step]) for i in range(0, len(daily), step)]
        user_rows.append({"id": uid, "name": x["username"] if x else "?", "hours": _hours(u["ms"]),
                          "movies": u["movies"], "episodes": u["episodes"], "last": u["last"],
                          "site_pct": round(100 * u["site"] / max(1, u["movies"] + u["episodes"])),
                          "activity": daily})

    # Populärast: flest olika personer
    pop = defaultdict(lambda: {"users": set(), "plays": 0, "row": None})
    for r in rows:
        k = r["lid"] or (r["show_key"] or r["rating_key"])
        p = pop[k]
        p["users"].add(r["user_id"])
        p["plays"] += 1
        p["row"] = r
    movies = _movies(conn, [r["lid"] for r in rows])
    popular = []
    for k, p in sorted(pop.items(), key=lambda kv: (-len(kv[1]["users"]), -kv[1]["plays"]))[:10]:
        r = p["row"]
        m = movies.get(r["lid"])
        popular.append({"title": m["title"] if m else (r["show_title"] or r["title"]), "poster": _poster(m, "w185"),
                        "url": f"/movies/{r['lid']}" if m else None, "people": len(p["users"]), "plays": p["plays"],
                        "kind": r["kind"]})

    # Nya titlar under perioden
    new_titles = conn.execute("SELECT COUNT(DISTINCT COALESCE(tmdb_id, rating_key)) FROM plex_items WHERE added_at>=? "
                              "AND added_at<?", (since, until or 2 ** 40)).fetchone()[0]

    # Ingen har sett: tillagda för mer än 90 dagar sedan, aldrig spelade (av någon, någonsin)
    seen = {r[0] for r in conn.execute("SELECT DISTINCT lid FROM watch_history WHERE lid IS NOT NULL")}
    seen_keys = {r[0] for r in conn.execute("SELECT DISTINCT COALESCE(show_key, rating_key) FROM watch_history")}
    cutoff = now - 90 * 86400
    have_history = bool(seen_keys)
    unwatched = []
    if have_history:
        cand = conn.execute("""SELECT p.rating_key, p.title, p.year, p.type, p.tmdb_id, p.added_at, m.poster_path
                               FROM plex_items p LEFT JOIN movies m ON m.id=p.tmdb_id
                               WHERE p.added_at < ? ORDER BY p.added_at""", (cutoff,)).fetchall()
        done = set()
        for c in cand:
            k = c["tmdb_id"] or c["rating_key"]
            if k in done or (c["tmdb_id"] and c["tmdb_id"] in seen) or c["rating_key"] in seen_keys:
                continue
            done.add(k)
            unwatched.append({"title": c["title"], "year": c["year"], "kind": c["type"], "added": c["added_at"],
                              "poster": _poster(c, "w185"), "url": f"/movies/{c['tmdb_id']}" if c["tmdb_id"] else None})
    total_titles = conn.execute("SELECT COUNT(DISTINCT COALESCE(tmdb_id, rating_key)) FROM plex_items").fetchone()[0]

    return {
        "period": period, "since": since, "until": until,
        "from": _local(since).date().isoformat(), "to": last_day.isoformat(),
        "first_day": first_day.isoformat() if first_ts else None, "today": today.isoformat(),
        "kpi": {"active": len(per), "users": len(users), "hours": _hours(sum(r["duration_ms"] or 0 for r in rows)),
                "plays": len(rows), "site_pct": round(100 * on_site / len(rows)) if rows else None,
                "new_titles": new_titles},
        "users": user_rows, "popular": popular,
        "unwatched": {"count": len(unwatched), "of": total_titles, "items": unwatched[:60],
                      "ready": have_history},
        "history_since": first_ts,
    }


def wrapped_year(now=None):
    """Årets sammanfattning visas i december (för året) och januari (för förra året)."""
    t = _local(now or time.time())
    if t.month == 12:
        return t.year
    if t.month == 1:
        return t.year - 1
    return None



# ---------- Översikt och grafer (adminens statistik, likt Tautulli) ----------

DECISION_NAMES = {"direct": "Direktuppspelning", "copy": "Direktström", "transcode": "Omkodning"}


def _range_info(since, until, last_day, first_ts, first_day, today, period):
    return {"period": period, "from": _local(since).date().isoformat(), "to": last_day.isoformat(),
            "first_day": first_day.isoformat() if first_ts else None, "today": today.isoformat(),
            "history_since": first_ts}


def _title_meta(conn, rows):
    """Affisch, länk och namn per titel (film eller serie) i raderna."""
    movies = _movies(conn, [r["lid"] for r in rows])
    keys = {r["show_key"] or r["rating_key"] for r in rows}
    thumbs = set()
    ks = list(keys)
    for i in range(0, len(ks), 500):
        ch = ks[i:i + 500]
        thumbs |= {x[0] for x in conn.execute(
            f"SELECT rating_key FROM plex_items WHERE thumb IS NOT NULL AND rating_key IN ({','.join('?' * len(ch))})", ch)}

    def meta(r):
        m = movies.get(r["lid"])
        key = r["show_key"] or r["rating_key"]
        if m:
            title = m["title"]
        elif r["kind"] == "episode":
            title = r["show_title"] or r["title"]
        else:
            title = r["title"]
        poster = _poster(m, "w185") or (f"/api/local/plex/thumb/{key}" if key in thumbs else None)
        return {"title": title, "year": m["year"] if m else None, "poster": poster,
                "url": f"/movies/{r['lid']}" if m else None}
    return meta


def _top_titles(rows, kind, meta, by_people):
    groups = {}
    for r in rows:
        if r["kind"] != kind:
            continue
        k = r["lid"] or (r["show_key"] or r["rating_key"])
        g = groups.setdefault(k, {"plays": 0, "people": set(), "ms": 0, "row": r, "last": 0})
        g["plays"] += 1
        g["people"].add(r["user_id"])
        g["ms"] += r["duration_ms"] or 0
        if r["viewed_at"] > g["last"]:
            g["last"], g["row"] = r["viewed_at"], r
    key = (lambda kv: (-len(kv[1]["people"]), -kv[1]["plays"])) if by_people else \
        (lambda kv: (-kv[1]["plays"], -kv[1]["ms"]))
    out = []
    for _k, g in sorted(groups.items(), key=key)[:10]:
        d = meta(g["row"])
        d.update(plays=g["plays"], people=len(g["people"]), hours=_hours(g["ms"]), last=g["last"])
        out.append(d)
    return out


def _peak(conn, since, until):
    """Flest samtidiga strömmar under perioden: från avläsningarna, och före dem från Tautullis start/slut-tider."""
    until = until or 2 ** 40
    row = conn.execute("""SELECT at, streams, transcodes FROM stream_samples WHERE at>=? AND at<?
                          ORDER BY streams DESC, at DESC LIMIT 1""", (since, until)).fetchone()
    best = {"streams": row["streams"], "at": row["at"], "transcodes": row["transcodes"]} if row else None
    first_sample = conn.execute("SELECT MIN(at) FROM stream_samples").fetchone()[0] or until
    ev = []
    for r in conn.execute("""SELECT started_at, viewed_at, decision FROM watch_history
                             WHERE started_at IS NOT NULL AND viewed_at>=? AND started_at<? AND started_at<?""",
                          (since, until, first_sample)):
        if r["viewed_at"] > r["started_at"]:
            tc = 1 if r["decision"] == "transcode" else 0
            ev.append((r["started_at"], 1, tc))
            ev.append((r["viewed_at"], -1, -tc))
    ev.sort(key=lambda e: (e[0], e[1]))
    cur = tcs = 0
    for at, d, tc in ev:
        cur += d
        tcs += tc
        if d > 0 and (not best or cur > best["streams"]):
            best = {"streams": cur, "at": at, "transcodes": tcs}
    return best


def home(period, start=None, end=None):
    """Översikten (likt Tautullis startsida): topplistor, senast sett, bibliotek och nyligen tillagt."""
    conn = db.connect()
    rng = _range(conn, period, start, end)
    since, until = rng[0], rng[1]
    rows = _history(conn, since, until)
    users = {r["id"]: r for r in conn.execute("SELECT id, username, thumb FROM users")}
    meta = _title_meta(conn, rows)

    per_user = {}
    for r in rows:
        u = per_user.setdefault(r["user_id"], {"plays": 0, "ms": 0, "last": 0})
        u["plays"] += 1
        u["ms"] += r["duration_ms"] or 0
        u["last"] = max(u["last"], r["viewed_at"])
    top_users = [{"name": users[uid]["username"] if uid in users else "?", "plays": u["plays"],
                  "hours": _hours(u["ms"]), "last": u["last"],
                  "thumb": users[uid]["thumb"] if uid in users else None}
                 for uid, u in sorted(per_user.items(), key=lambda kv: -kv[1]["ms"])[:10]]

    plat = Counter(r["platform"] for r in rows if r.get("platform"))
    plat_users = defaultdict(set)
    for r in rows:
        if r.get("platform"):
            plat_users[r["platform"]].add(r["user_id"])
    top_platforms = [{"name": n, "plays": c, "people": len(plat_users[n])} for n, c in plat.most_common(10)]

    recent = []
    for r in sorted(rows, key=lambda x: -x["viewed_at"])[:10]:
        d = meta(r)
        ep = r["kind"] == "episode"
        d.update(user=users[r["user_id"]]["username"] if r["user_id"] in users else "?", at=r["viewed_at"],
                 kind=r["kind"], episode=r["title"] if ep else None, platform=r.get("platform"))
        recent.append(d)

    # Bibliotek: antal titlar och visningar under perioden
    sec_of = {}
    for x in conn.execute("SELECT rating_key, section_key FROM plex_items"):
        sec_of[x[0]] = x[1]
    lib_plays, lib_last = Counter(), {}
    for r in rows:
        s = sec_of.get(r["show_key"] or r["rating_key"])
        if s:
            lib_plays[s] += 1
            lib_last[s] = max(lib_last.get(s, 0), r["viewed_at"])
    libraries = []
    for s in conn.execute("SELECT key, title, type, item_count FROM plex_sections ORDER BY type, title"):
        libraries.append({"title": s["title"], "type": s["type"], "items": s["item_count"],
                          "plays": lib_plays.get(s["key"], 0), "last": lib_last.get(s["key"])})

    recently_added = []
    for r in conn.execute("""SELECT p.rating_key, p.title, p.year, p.type, p.tmdb_id, p.added_at, p.thumb, m.poster_path
                             FROM plex_items p LEFT JOIN movies m ON m.id=p.tmdb_id
                             WHERE p.added_at IS NOT NULL ORDER BY p.added_at DESC LIMIT 16"""):
        recently_added.append({"title": r["title"], "year": r["year"], "kind": r["type"], "added": r["added_at"],
                               "poster": _poster(r, "w185") or (f"/api/local/plex/thumb/{r['rating_key']}" if r["thumb"] else None),
                               "url": f"/movies/{r['tmdb_id']}" if r["tmdb_id"] else None})

    peak = _peak(conn, since, until)
    d = _range_info(*rng, period)
    d.update({
        "plays": len(rows), "hours": _hours(sum(r["duration_ms"] or 0 for r in rows)),
        "top_movies": _top_titles(rows, "movie", meta, False), "popular_movies": _top_titles(rows, "movie", meta, True),
        "top_shows": _top_titles(rows, "episode", meta, False), "popular_shows": _top_titles(rows, "episode", meta, True),
        "top_users": top_users, "top_platforms": top_platforms, "recent": recent, "peak": peak,
        "libraries": libraries, "recently_added": recently_added,
        "collecting_since": conn.execute("SELECT MIN(started) FROM stream_sessions").fetchone()[0],
        "with_platform": sum(1 for r in rows if r.get("platform")),
    })
    return d


def graphs(period, start=None, end=None, user_id=None):
    """Graferna (likt Tautullis Graphs). Varje serie har visningar och speltid (minuter)."""
    conn = db.connect()
    rng = _range(conn, period, start, end)
    since, until, last_day = rng[0], rng[1], rng[2]
    rows = _history(conn, since, until, user_id=user_id)
    users = {r["id"]: r["username"] for r in conn.execute("SELECT id, username FROM users")}

    first = _local(since).date()
    ndays = max(1, (last_day - first).days + 1)
    day_list = [(first + datetime.timedelta(days=i)).isoformat() for i in range(ndays)]
    idx = {d: i for i, d in enumerate(day_list)}

    def blank(n, keys):
        return {k: {"plays": [0] * n, "minutes": [0] * n} for k in keys}

    kinds = ("movie", "episode")
    daily = blank(ndays, kinds)
    weekday = blank(7, kinds)
    hour = blank(24, kinds)
    stream_daily = blank(ndays, DECISION_NAMES)
    by_user, by_plat = defaultdict(lambda: blank(1, kinds)), defaultdict(lambda: blank(1, kinds))
    st_user, st_plat = defaultdict(lambda: blank(1, DECISION_NAMES)), defaultdict(lambda: blank(1, DECISION_NAMES))

    def add(series, key, i, mins):
        series[key]["plays"][i] += 1
        series[key]["minutes"][i] += mins

    for r in rows:
        mins = round((r["duration_ms"] or 0) / 60000)
        end_t = _local(r["viewed_at"])
        start_ts = r.get("started_at") or (r["viewed_at"] - (r["duration_ms"] or 0) // 1000)
        st = _local(start_ts)
        k = r["kind"]
        i = idx.get(end_t.date().isoformat())
        if i is not None:
            add(daily, k, i, mins)
        add(weekday, k, end_t.weekday(), mins)
        add(hour, k, st.hour, mins)
        add(by_user[r["user_id"]], k, 0, mins)
        if r.get("platform"):
            add(by_plat[r["platform"]], k, 0, mins)
        dec = r.get("decision")
        if dec in DECISION_NAMES:
            if i is not None:
                add(stream_daily, dec, i, mins)
            add(st_user[r["user_id"]], dec, 0, mins)
            if r.get("platform"):
                add(st_plat[r["platform"]], dec, 0, mins)

    def top(groups, names, keys):
        def tot(g):
            return sum(g[k]["plays"][0] for k in keys)
        out = []
        for key, g in sorted(groups.items(), key=lambda kv: -tot(kv[1]))[:10]:
            out.append({"name": names(key), **{k: {"plays": g[k]["plays"][0], "minutes": g[k]["minutes"][0]}
                                                for k in keys}})
        return out

    # Per månad: tolv månader fram till periodens slut
    months = []
    y, m = last_day.year, last_day.month
    for _ in range(12):
        months.append((y, m))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    months.reverse()
    m_start = int(datetime.datetime(months[0][0], months[0][1], 1, tzinfo=_tz()).timestamp())
    m_end = _day_start(last_day + datetime.timedelta(days=1))
    monthly = blank(12, kinds)
    midx = {ym: i for i, ym in enumerate(months)}
    for r in _history(conn, m_start, m_end, user_id=user_id):
        t = _local(r["viewed_at"])
        i = midx.get((t.year, t.month))
        if i is not None:
            add(monthly, r["kind"], i, round((r["duration_ms"] or 0) / 60000))

    d = _range_info(*rng, period)
    d.update({
        "days": day_list, "daily": daily, "weekday": weekday, "hour": hour,
        "months": [f"{MONTHS[mm - 1]} {str(yy)[2:]}" for yy, mm in months], "monthly": monthly,
        "top_users": top(by_user, lambda uid: users.get(uid, "?"), kinds),
        "top_platforms": top(by_plat, lambda p: p, kinds),
        "stream_daily": stream_daily,
        "stream_users": top(st_user, lambda uid: users.get(uid, "?"), DECISION_NAMES),
        "stream_platforms": top(st_plat, lambda p: p, DECISION_NAMES),
        "decision_names": DECISION_NAMES,
        "with_platform": sum(1 for r in rows if r.get("platform")),
        "with_decision": sum(1 for r in rows if r.get("decision")), "plays": len(rows),
        "users": [{"id": uid, "name": n} for uid, n in sorted(users.items(), key=lambda kv: kv[1].lower())],
        "user_id": user_id,
    })
    return d
