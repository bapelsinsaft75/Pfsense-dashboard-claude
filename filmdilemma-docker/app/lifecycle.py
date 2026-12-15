"""Library lifecycle: tar bort filmer och avsnitt som ingen tittar på längre – varnar först.

Samma tre regler som i Mediarium (egen kod, samma beteende):
  * Filmer som setts för länge sedan  – senast sedd för minst N dagar sedan (av någon).
  * Filmer som ingen har sett          – aldrig sedd, N dagar efter att den kom (nedladdad eller i Plex, det senare).
                                         Bara filmer som Plex faktiskt har räknas.
  * Serier som setts för länge sedan   – hela serien: alla nedladdade avsnitt är sedda och det senast sedda
                                         sågs för minst N dagar sedan. Enskilda avsnitt tas aldrig bort.
  * Filmer med IMDb-betyg under X       – egen regel (Filmkväll), betyg från IMDb:s datafiler, annars Radarr.
  * Filmer med TMDB-betyg under X       – egen regel (Filmkväll), betyg från TMDB-importen, annars Radarr.
  Filmer utan betyg matchar aldrig betygsreglerna.

Aldrig: titel med en "behåll"-tagg i Radarr/Sonarr, titel som någon tryckt Behåll på, film/avsnitt som laddats
ner igen efter att det sågs senast, och en fil med flera avsnitt om inte alla matchar.

Flöde: Provkörning (ändrar inget) -> Skarpt läge (bara efter provkörning med samma regler) -> titlarna läggs på
hyllan "Försvinner snart" med dagar kvar -> när dagarna gått och titeln fortfarande matchar tas filen bort via
Radarr/Sonarr (deras papperskorg används om den är på), titeln slutar bevakas så att den inte laddas ner igen.
Högst 50 borttagningar per körning. En körning tar aldrig bort något som den själv just lade på hyllan.
Allt kräver att tittarhistoriken lästs från alla Plex-servrar de senaste två dygnen.
"""
import asyncio
import json
import logging
import math
import threading
import time

import httpx

from . import arr, db, plex

log = logging.getLogger("lifecycle")

MAX_PER_RUN = 50
MAX_SHELF = 200
FRESH_SECONDS = 2 * 86400
DAY = 86400
RULES = ("movies_watched", "movies_unwatched", "episodes_watched")
RATING_RULES = ("imdb_below", "tmdb_below")
DEFAULT = {
    "enabled": False,
    "act": False,
    "dry_key": "",
    "rules": {
        "movies_watched": {"on": False, "days": 365},
        "movies_unwatched": {"on": False, "days": 180},
        "episodes_watched": {"on": False, "days": 90},
        "imdb_below": {"on": False, "rating": 5.5},
        "tmdb_below": {"on": False, "rating": 5.5},
        "grace_days": 14,
        "keep_tags": [],
        "exclude_sections": [],
        "dry_ignore_keeps": False,
    },
}
_run_lock = threading.Lock()


class LifecycleError(Exception):
    pass


# ---------- Inställningar ----------

def settings():
    try:
        s = json.loads(db.get_meta("lifecycle") or "{}")
    except ValueError:
        s = {}
    out = json.loads(json.dumps(DEFAULT))
    out.update({k: s[k] for k in ("enabled", "act", "dry_key") if k in s})
    r = s.get("rules") or {}
    for k in RULES:
        if isinstance(r.get(k), dict):
            out["rules"][k] = {"on": bool(r[k].get("on")), "days": _days(r[k].get("days"), out["rules"][k]["days"])}
    for k in RATING_RULES:
        if isinstance(r.get(k), dict):
            out["rules"][k] = {"on": bool(r[k].get("on")), "rating": _rating(r[k].get("rating"), 5.5)}
    out["rules"]["grace_days"] = _days(r.get("grace_days"), 14)
    out["rules"]["keep_tags"] = _tags(r.get("keep_tags"))
    out["rules"]["exclude_sections"] = _sections(r.get("exclude_sections"))
    out["rules"]["dry_ignore_keeps"] = bool(r.get("dry_ignore_keeps"))
    return out


def _days(v, default):
    try:
        return max(1, min(3650, int(v)))
    except (TypeError, ValueError):
        return default


def _rating(v, default):
    try:
        return round(max(0.1, min(10.0, float(str(v).replace(",", ".")))), 1)
    except (TypeError, ValueError):
        return default


def _sections(v):
    """Plex-bibliotek (nycklar) som aldrig rörs."""
    return sorted({str(x)[:40] for x in (v or []) if isinstance(x, (str, int)) and str(x).strip()})[:100]


def sections():
    return [{"key": r["key"], "title": r["title"], "type": r["type"], "count": r["item_count"]}
            for r in db.connect().execute("SELECT key, title, type, item_count FROM plex_sections ORDER BY type, title")]


def _tags(v):
    if isinstance(v, str):
        v = v.split(",")
    out = []
    for t in v or []:
        t = str(t).strip()[:60]
        if t and t.lower() not in [x.lower() for x in out]:
            out.append(t)
    return out[:30]


def clean_rules(r):
    """Regler från adminsidan -> giltiga regler."""
    r = r if isinstance(r, dict) else {}
    out = {}
    for k in RULES:
        x = r.get(k) if isinstance(r.get(k), dict) else {}
        out[k] = {"on": bool(x.get("on")), "days": _days(x.get("days"), DEFAULT["rules"][k]["days"])}
    for k in RATING_RULES:
        x = r.get(k) if isinstance(r.get(k), dict) else {}
        out[k] = {"on": bool(x.get("on")), "rating": _rating(x.get("rating"), DEFAULT["rules"][k]["rating"])}
    g = _days(r.get("grace_days"), 14)
    out["grace_days"] = min(365, g)
    out["keep_tags"] = _tags(r.get("keep_tags"))
    out["exclude_sections"] = _sections(r.get("exclude_sections"))
    out["dry_ignore_keeps"] = bool(r.get("dry_ignore_keeps"))   # gäller bara provkörningen, inte skarpt läge
    return out


def rules_key(r):
    return json.dumps({k: r[k] for k in (*RULES, *RATING_RULES, "grace_days")} | {"keep_tags": sorted(t.lower() for t in r["keep_tags"]),
                         "exclude_sections": sorted(r.get("exclude_sections") or [])},
                      sort_keys=True)


def any_rule(r):
    return any(r[k]["on"] for k in (*RULES, *RATING_RULES))


def save_settings(s):
    db.set_meta("lifecycle", json.dumps(s))


def status():
    try:
        return json.loads(db.get_meta("lifecycle_status") or "{}")
    except ValueError:
        return {}


def _save_status(**kw):
    st = status()
    st.update(kw)
    db.set_meta("lifecycle_status", json.dumps(st))


def removed_log():
    try:
        return json.loads(db.get_meta("lifecycle_log") or "[]")
    except ValueError:
        return []


def _log_removed(entries):
    if not entries:
        return
    db.set_meta("lifecycle_log", json.dumps((entries + removed_log())[:300]))


def watch_fresh():
    try:
        return time.time() - int(db.get_meta("hist_ok_at") or 0) <= FRESH_SECONDS
    except ValueError:
        return False


def configured():
    return arr.configured("radarr") or arr.configured("sonarr")


# ---------- Radarr / Sonarr ----------

def _client():
    return httpx.AsyncClient(timeout=120)


async def _get(c, kind, path, **params):
    return await arr._get(c, kind, path, **params)


async def _tag_names(c, kind):
    try:
        return {t["id"]: str(t.get("label") or "") for t in await _get(c, kind, "/api/v3/tag")}
    except (httpx.HTTPError, ValueError, arr.ArrError):
        return {}


async def all_tags():
    """Taggar i Radarr och Sonarr (för "Behåll alltid titlar taggade")."""
    out = []
    async with _client() as c:
        for kind in ("radarr", "sonarr"):
            if arr.configured(kind):
                for t in (await _tag_names(c, kind)).values():
                    if t and t.lower() not in [x.lower() for x in out]:
                        out.append(t)
    return sorted(out, key=str.lower)


def _kept(conn):
    return {(r["kind"], r["item_id"]) for r in conn.execute("SELECT kind, item_id FROM lifecycle_keeps")}


def _ago(ts, now):
    return max(0, int((now - ts) // DAY))


async def _episode_map(c, conn, show_keys):
    """rating_key -> (säsong, avsnitt) för serierna; hämtas från Plex för avsnitt som setts men inte är kända."""
    if not show_keys:
        return {}
    q = ",".join("?" * len(show_keys))
    unknown = {r[0] for r in conn.execute(
        f"""SELECT DISTINCT h.show_key FROM watch_history h LEFT JOIN plex_episodes e ON e.rating_key=h.rating_key
            WHERE h.kind='episode' AND h.show_key IN ({q}) AND e.rating_key IS NULL""", list(show_keys))}
    if unknown and plex.configured():
        servers = sorted(plex.servers(), key=lambda s: -len(s.prefix or ""))
        async with plex._lan_client() as pc:
            for sk in unknown:
                srv = next((s for s in servers if s.prefix and sk.startswith(s.prefix)), None) or \
                    next((s for s in servers if not s.prefix), None)
                if not srv:
                    continue
                raw = sk[len(srv.prefix):] if srv.prefix else sk
                try:
                    r = await pc.get(f"{srv.url}/library/metadata/{raw}/allLeaves", headers=plex._headers(srv.token))
                    if r.status_code != 200:
                        continue
                    leaves = r.json().get("MediaContainer", {}).get("Metadata", []) or []
                except (httpx.HTTPError, ValueError):
                    continue
                rows = [(srv.key(str(x["ratingKey"])), sk, int(x.get("parentIndex") or 0), int(x.get("index") or 0))
                        for x in leaves if x.get("ratingKey") and x.get("index") is not None]
                with conn:
                    conn.executemany("INSERT OR REPLACE INTO plex_episodes(rating_key, show_key, season, episode) "
                                     "VALUES(?,?,?,?)", rows)
    out = {}
    for r in conn.execute(f"SELECT rating_key, season, episode FROM plex_episodes WHERE show_key IN ({q})",
                          list(show_keys)):
        out[r["rating_key"]] = (r["season"], r["episode"])
    return out


def _poster_for(conn, lid, images=None):
    from .stats import _movies, _poster
    m = _movies(conn, [lid]).get(lid) if lid else None
    p = _poster(m, "w342")
    if p:
        return p
    for im in images or []:      # Radarr/Sonarr: bara TMDB:s bildserver (den enda som sidan får ladda från)
        u = im.get("remoteUrl") or ""
        if im.get("coverType") == "poster" and u.startswith("https://image.tmdb.org/"):
            return u
    return None


async def candidates(rules, now=None, ignore_keeps=False):
    """Titlar som reglerna matchar just nu (utan de som har Behåll). Äldst väntande först.
    ignore_keeps: provkörningen kan visa även behållna titlar (markerade kept)."""
    now = now or int(time.time())
    conn = db.connect()
    keep_tags = {t.lower() for t in rules["keep_tags"]}
    kept = _kept(conn)
    if ignore_keeps:
        kept_marks, kept = kept, set()
    else:
        kept_marks = set()
    excl = list(rules.get("exclude_sections") or [])
    excl_tmdb = set()
    if excl:
        q = ",".join("?" * len(excl))
        # En titel som finns i ett undantaget bibliotek rörs aldrig (även om den också finns i ett annat)
        excl_tmdb = {r[0] for r in conn.execute(
            f"SELECT DISTINCT tmdb_id FROM plex_items WHERE section_key IN ({q}) AND tmdb_id IS NOT NULL", excl)}
    items = []
    async with _client() as c:
        mw, mu, ew = rules["movies_watched"], rules["movies_unwatched"], rules["episodes_watched"]
        ib, tb = rules["imdb_below"], rules["tmdb_below"]
        if (mw["on"] or mu["on"] or ib["on"] or tb["on"]) and arr.configured("radarr"):
            tags = await _tag_names(c, "radarr")
            last = {r[0]: r[1] for r in conn.execute(
                "SELECT lid, MAX(viewed_at) FROM watch_history WHERE kind='movie' AND lid IS NOT NULL GROUP BY lid")}
            in_plex = {r[0]: r[1] or 0 for r in conn.execute(
                "SELECT tmdb_id, MAX(added_at) FROM plex_items WHERE type='movie' AND tmdb_id IS NOT NULL GROUP BY tmdb_id")}
            imdb_r, tmdb_r = {}, {}
            imdb_ids = {r[0]: r[1] for r in conn.execute(
                "SELECT id, imdb_id FROM movies WHERE imdb_id IS NOT NULL AND id < ?", (db.TV_OFFSET,))}
            if ib["on"]:
                imdb_r = {r[0]: r[1] for r in conn.execute("SELECT tconst, rating FROM imdb_titles WHERE rating IS NOT NULL")}
            if tb["on"]:
                tmdb_r = {r[0]: r[1] for r in conn.execute(
                    "SELECT id, vote_average FROM movies WHERE vote_count > 0 AND id < ?", (db.TV_OFFSET,))}
            for m in await _get(c, "radarr", "/api/v3/movie"):
                f = m.get("movieFile") or {}
                if not m.get("hasFile") or not f.get("id"):
                    continue
                if ("movie", m["id"]) in kept or keep_tags & {tags.get(t, "").lower() for t in m.get("tags") or []}:
                    continue
                tmdb = m.get("tmdbId")
                if tmdb in excl_tmdb:
                    continue
                got = arr._ts(f.get("dateAdded")) or 0
                lw = last.get(tmdb)
                title = f"{m.get('title') or '?'}" + (f" ({m['year']})" if m.get("year") else "")
                imdb = m.get("imdbId") or imdb_ids.get(tmdb)
                base = {"kind": "movie", "id": m["id"], "file_id": f["id"], "file_ids": [f["id"]], "series_id": None,
                        "title": title, "lid": tmdb, "ep_ids": [], "kept": ("movie", m["id"]) in kept_marks,
                        "tmdb_url": f"https://www.themoviedb.org/movie/{tmdb}" if tmdb else None,
                        "imdb_url": f"https://www.imdb.com/title/{imdb}/" if imdb else None, "images": m.get("images")}
                if lw and got > lw:       # nedladdad igen efter att den sågs: någon vill se den igen
                    continue
                why = []
                if lw:
                    if mw["on"] and lw <= now - mw["days"] * DAY:
                        why.append((f"Sågs senast för {_ago(lw, now)} dagar sedan", lw + mw["days"] * DAY))
                elif mu["on"] and tmdb in in_plex:
                    arrived = max(got, in_plex[tmdb] or 0)
                    if arrived and arrived <= now - mu["days"] * DAY:
                        why.append((f"Ingen har sett den på {_ago(arrived, now)} dagar", arrived + mu["days"] * DAY))
                rt = m.get("ratings") or {}
                if ib["on"]:
                    v = imdb_r.get(imdb) or (rt.get("imdb") or {}).get("value")
                    if v and float(v) < ib["rating"]:
                        why.append((f"IMDb {float(v):.1f}".replace(".", ","), got))
                if tb["on"]:
                    v = tmdb_r.get(tmdb) or (rt.get("tmdb") or {}).get("value")
                    if v and float(v) < tb["rating"]:
                        why.append((f"TMDB {float(v):.1f}".replace(".", ","), got))
                if why:
                    items.append(base | {"reason": " · ".join(w[0] for w in why), "since": min(w[1] for w in why)})
        if ew["on"] and arr.configured("sonarr"):
            tags = await _tag_names(c, "sonarr")
            shows = {}
            for r in conn.execute("SELECT tmdb_id, rating_key FROM plex_items WHERE type='show' AND tmdb_id IS NOT NULL"):
                shows.setdefault(r[0], []).append(r[1])
            cutoff = now - ew["days"] * DAY
            series = [s for s in await _get(c, "sonarr", "/api/v3/series")
                      if (s.get("statistics") or {}).get("episodeFileCount")]
            want, lid_of = {}, {}
            for s in series:
                if ("series", s["id"]) in kept or keep_tags & {tags.get(t, "").lower() for t in s.get("tags") or []}:
                    continue
                lid = db.TV_OFFSET + int(s.get("tmdbId") or 0) if s.get("tmdbId") else None
                keys = shows.get(lid) if lid else None
                if not keys or lid in excl_tmdb:
                    continue
                q = ",".join("?" * len(keys))
                old = conn.execute(f"SELECT 1 FROM watch_history WHERE kind='episode' AND show_key IN ({q}) "
                                   "AND viewed_at<=? LIMIT 1", [*keys, cutoff]).fetchone()
                if old:
                    want[s["id"]] = (s, keys)
                    lid_of[s["id"]] = lid
            emap = await _episode_map(c, conn, [k for _, ks in want.values() for k in ks])
            for sid, (s, keys) in want.items():
                q = ",".join("?" * len(keys))
                lw = {}
                for r in conn.execute(f"SELECT rating_key, MAX(viewed_at) FROM watch_history WHERE kind='episode' "
                                      f"AND show_key IN ({q}) GROUP BY rating_key", keys):
                    se = emap.get(r[0])
                    if se:
                        lw[se] = max(lw.get(se, 0), r[1])
                if not lw:
                    continue
                try:
                    eps = await _get(c, "sonarr", "/api/v3/episode", seriesId=sid)
                    files = {f["id"]: f for f in await _get(c, "sonarr", "/api/v3/episodefile", seriesId=sid)}
                except (httpx.HTTPError, ValueError) as e:
                    log.info("Lifecycle: Sonarr svarade inte för %s: %s", s.get("title"), e)
                    continue
                # Hela serien: varje nedladdat avsnitt måste vara sett, inget får ha laddats ner igen efter att det
                # sågs, och det senast sedda avsnittet måste ha setts för minst N dagar sedan
                with_file = [e for e in eps if e.get("hasFile") and e.get("episodeFileId")]
                if not with_file:
                    continue
                seen = []
                ok_all = True
                for e in with_file:
                    x = lw.get((e.get("seasonNumber"), e.get("episodeNumber")))
                    f = files.get(e["episodeFileId"])
                    if not x or not f or (arr._ts(f.get("dateAdded")) or 0) > x:
                        ok_all = False
                        break
                    seen.append(x)
                if not ok_all or max(seen) > cutoff:
                    continue
                newest = max(seen)
                n = len(with_file)
                year = f" ({s['year']})" if s.get("year") else ""
                imdb = s.get("imdbId")
                items.append({"kind": "series", "id": sid, "file_id": None, "series_id": sid,
                              "file_ids": sorted({e["episodeFileId"] for e in with_file}),
                              "title": f"{s.get('title') or '?'}{year}", "lid": lid_of[sid],
                              "ep_ids": [e["id"] for e in with_file], "kept": ("series", sid) in kept_marks,
                              "reason": f"Alla {n} avsnitt sedda, senast för {_ago(newest, now)} dagar sedan",
                              "since": newest + ew["days"] * DAY, "images": s.get("images"),
                              "tmdb_url": f"https://www.themoviedb.org/tv/{s['tmdbId']}",
                              "imdb_url": f"https://www.imdb.com/title/{imdb}/" if imdb else None})
    items.sort(key=lambda x: x["since"])
    return items


async def _remove(c, it):
    """Slutar bevaka först (så att inget laddas ner igen även om borttagningen avbryts halvvägs), tar sedan bort filerna."""
    if it["kind"] == "movie":
        base, h = arr.cfg("radarr")["url"], arr._h("radarr")
        m = await _get(c, "radarr", f"/api/v3/movie/{it['id']}")
        if m.get("monitored"):
            m["monitored"] = False
            (await c.put(f"{base}/api/v3/movie/{it['id']}", json=m, headers=h)).raise_for_status()
        r = await c.delete(f"{base}/api/v3/moviefile/{it['file_id']}", headers=h)
        if r.status_code not in (200, 202, 204, 404):
            r.raise_for_status()
    elif it["kind"] == "series":
        # Hela serien: serien och alla avsnitt slutar bevakas, sedan tas alla avsnittsfiler bort
        # (seriens mapp och posten i Sonarr finns kvar)
        base, h = arr.cfg("sonarr")["url"], arr._h("sonarr")
        sr = await _get(c, "sonarr", f"/api/v3/series/{it['id']}")
        if sr.get("monitored"):
            sr["monitored"] = False
            (await c.put(f"{base}/api/v3/series/{it['id']}", json=sr, headers=h)).raise_for_status()
        if it["ep_ids"]:
            (await c.put(f"{base}/api/v3/episode/monitor", json={"episodeIds": it["ep_ids"], "monitored": False},
                         headers=h)).raise_for_status()
        for fid in it["file_ids"]:
            r = await c.delete(f"{base}/api/v3/episodefile/{fid}", headers=h)
            if r.status_code not in (200, 202, 204, 404):
                r.raise_for_status()
    else:
        raise ValueError("okänd typ")


# ---------- Körning ----------

async def dry_run(rules):
    items = await candidates(rules, ignore_keeps=rules.get("dry_ignore_keeps"))
    conn = db.connect()
    out = []
    for it in items:
        d = {k: it.get(k) for k in ("kind", "id", "title", "reason", "kept", "tmdb_url", "imdb_url")}
        d["poster"] = _poster_for(conn, it.get("lid"), it.get("images"))
        d["url"] = f"/movies/{it['lid']}" if it.get("lid") else None
        out.append(d)
    return out


async def run(force=False):
    """Lägger nya titlar på hyllan, tar bort det som inte matchar längre och tar bort det vars dagar gått."""
    if not _run_lock.acquire(blocking=False):
        return {"busy": True}
    try:
        return await _run(force)
    finally:
        _run_lock.release()


async def _run(force):
    s = settings()
    rules = s["rules"]
    now = int(time.time())
    if not (s["enabled"] and s["act"] and any_rule(rules)):
        return {"skipped": True}
    if not force and now - int(status().get("last_run") or 0) < DAY - 600:
        return {"skipped": True}
    if not watch_fresh():
        msg = ("Tittarhistoriken har inte lästs från alla Plex-servrar de senaste två dygnen, så inget togs bort. "
               "Tryck Hämta historik nu under Statistik och kontrollera att alla servrar svarar.")
        _save_status(error=msg, last_try=now)
        return {"error": msg}
    try:
        items = await candidates(rules, now)
    except (httpx.HTTPError, ValueError, arr.ArrError) as e:
        _save_status(error=f"Radarr/Sonarr svarade inte: {e}", last_try=now)
        return {"error": str(e)}
    conn = db.connect()
    flags = {(r["kind"], r["item_id"]): r for r in conn.execute("SELECT * FROM lifecycle_flags")}
    due = now + rules["grace_days"] * DAY
    current = set()
    with conn:
        for it in items:
            k = (it["kind"], it["id"])
            current.add(k)
            if k in flags:
                conn.execute("UPDATE lifecycle_flags SET title=?, reason=?, series_id=?, file_id=?, lid=? "
                             "WHERE kind=? AND item_id=?", (it["title"], it["reason"], it["series_id"], it["file_id"],
                                                            it["lid"], *k))
            else:
                conn.execute("INSERT INTO lifecycle_flags(kind, item_id, series_id, file_id, title, reason, lid, "
                             "flagged_at, due_at) VALUES(?,?,?,?,?,?,?,?,?)",
                             (*k, it["series_id"], it["file_id"], it["title"], it["reason"], it["lid"], now, due))
        for k in flags:
            if k not in current:
                conn.execute("DELETE FROM lifecycle_flags WHERE kind=? AND item_id=?", k)
    # Bara titlar som redan låg på hyllan kan vara klara: en titel som lades dit nu har alla dagar kvar
    ready = [it for it in items if (it["kind"], it["id"]) in flags and flags[(it["kind"], it["id"])]["due_at"] <= now]
    ready = ready[:MAX_PER_RUN]
    removed, failed, logged = [], [], []
    async with _client() as c:
        for it in ready:
            kept = _kept(conn)
            if (it["kind"] == "movie" and ("movie", it["id"]) in kept) or \
                    (it["kind"] in ("episode", "series") and ("series", it["series_id"]) in kept):
                continue
            try:
                await _remove(c, it)
            except (httpx.HTTPError, ValueError, arr.ArrError) as e:
                log.warning("Library lifecycle kunde inte ta bort %s: %s", it["title"], e)
                failed.append(it["title"])
                continue
            with conn:
                conn.execute("DELETE FROM lifecycle_flags WHERE kind=? AND item_id=?", (it["kind"], it["id"]))
            removed.append(it["title"])
            logged.append({"at": now, "title": it["title"], "reason": it["reason"], "kind": it["kind"]})
            log.info("Library lifecycle tog bort %s (%s)", it["title"], it["reason"])
    _log_removed(logged)
    _save_status(last_run=now, last_try=now, last_removed=len(removed), failed=failed, error=None)
    return {"flagged": len(items) - len(removed), "removed": removed, "failed": failed}


def clear_shelf():
    with db.connect() as conn:
        conn.execute("DELETE FROM lifecycle_flags")


# ---------- Hyllan och Behåll ----------

def shelf():
    s = settings()
    if not (s["enabled"] and s["act"]):
        return []
    from .stats import _movies, _poster
    conn = db.connect()
    rows = conn.execute("SELECT * FROM lifecycle_flags ORDER BY due_at, title LIMIT ?", (MAX_SHELF,)).fetchall()
    movies = _movies(conn, [r["lid"] for r in rows])
    now = time.time()
    out = []
    for r in rows:
        m = movies.get(r["lid"])
        out.append({"kind": r["kind"], "id": r["item_id"], "title": r["title"], "reason": r["reason"],
                    "days_left": max(0, math.ceil((r["due_at"] - now) / DAY)), "due_at": r["due_at"],
                    "poster": _poster(m, "w185"), "url": f"/movies/{r['lid']}" if m else None})
    return out


def keep(kind, item_id, who):
    """Behåll: en film skyddar filmen, ett avsnitt skyddar hela serien. Bara titlar som ligger på hyllan."""
    conn = db.connect()
    f = conn.execute("SELECT * FROM lifecycle_flags WHERE kind=? AND item_id=?", (kind, item_id)).fetchone()
    if not f:
        raise LifecycleError("Titeln ligger inte på hyllan längre.")
    now = int(time.time())
    with conn:
        if kind == "movie":
            conn.execute("INSERT OR REPLACE INTO lifecycle_keeps(kind, item_id, title, kept_by, kept_at) VALUES(?,?,?,?,?)",
                         ("movie", item_id, f["title"], who, now))
            conn.execute("DELETE FROM lifecycle_flags WHERE kind='movie' AND item_id=?", (item_id,))
        else:
            show = (f["title"] or "").rsplit(" – ", 1)[0] if kind == "episode" else f["title"]
            sid = f["series_id"] or f["item_id"]
            conn.execute("INSERT OR REPLACE INTO lifecycle_keeps(kind, item_id, title, kept_by, kept_at) VALUES(?,?,?,?,?)",
                         ("series", sid, show, who, now))
            conn.execute("DELETE FROM lifecycle_flags WHERE kind IN ('episode','series') AND series_id=?", (sid,))


def keep_direct(kind, item_id, title, who):
    """Admin: behåll en film eller serie direkt (t.ex. från provkörningen), även om den inte ligger på hyllan."""
    if kind not in ("movie", "series"):
        raise LifecycleError("Ogiltig titel.")
    conn = db.connect()
    with conn:
        conn.execute("INSERT OR REPLACE INTO lifecycle_keeps(kind, item_id, title, kept_by, kept_at) VALUES(?,?,?,?,?)",
                     (kind, item_id, (title or "")[:200] or None, who, int(time.time())))
        if kind == "movie":
            conn.execute("DELETE FROM lifecycle_flags WHERE kind='movie' AND item_id=?", (item_id,))
        else:
            conn.execute("DELETE FROM lifecycle_flags WHERE kind IN ('episode','series') AND series_id=?", (item_id,))


def unkeep(kind, item_id):
    with db.connect() as conn:
        conn.execute("DELETE FROM lifecycle_keeps WHERE kind=? AND item_id=?", (kind, item_id))


def keeps():
    return [dict(r) for r in db.connect().execute(
        "SELECT kind, item_id AS id, title, kept_by, kept_at FROM lifecycle_keeps ORDER BY kept_at DESC")]


def admin_payload():
    s = settings()
    n = db.connect().execute("SELECT COUNT(*) FROM lifecycle_flags").fetchone()[0]
    return {"enabled": s["enabled"], "act": s["act"], "rules": s["rules"],
            "dry_ok": bool(s["dry_key"]) and s["dry_key"] == rules_key(s["rules"]),
            "status": status(), "keeps": keeps(), "on_shelf": n, "watch_fresh": watch_fresh(),
            "hist_ok_at": int(db.get_meta("hist_ok_at") or 0) or None,
            "sections": sections(),
            "radarr": arr.configured("radarr"), "sonarr": arr.configured("sonarr"),
            "limit": MAX_PER_RUN, "removed": removed_log()[:100]}


async def loop():
    """Kollar varje timme; kör reglerna en gång per dygn när skarpt läge är på."""
    await asyncio.sleep(90)
    while True:
        try:
            await run()
        except Exception as e:  # noqa: BLE001
            log.warning("Library lifecycle misslyckades: %s", e)
        await asyncio.sleep(3600)
