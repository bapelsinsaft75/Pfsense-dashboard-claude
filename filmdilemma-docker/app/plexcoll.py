"""Skicka egna listor, maratonplaner (filmserier) och gemensamt filmval till Plex som samlingar (Collections).

En samling i Plex hör till ett bibliotek, så en lista med både filmer och serier (eller titlar på två servrar)
blir en samling per bibliotek. Samlingen får samma namn och ordning som listan (anpassad sortering) och syns
för alla som har tillgång till biblioteket. Bara titlar som finns i Plex kommer med.

Samlingar från gemensamt filmval tas bort automatiskt efter några dagar.
"""
import asyncio
import logging
import time
from urllib.parse import quote

import httpx

from . import db, explore, plex, swipe, userlists

log = logging.getLogger("filmdilemma.plexcoll")

SCHEMA = """
CREATE TABLE IF NOT EXISTS plex_collections (
    source TEXT NOT NULL,          -- lista | serie | swipe
    source_id TEXT NOT NULL,
    server TEXT NOT NULL,          -- "" = huvudservern, "s2:" = andra servern
    section TEXT NOT NULL,         -- bibliotekets id (utan prefix)
    coll_rk TEXT NOT NULL,         -- samlingens ratingKey i Plex
    title TEXT,
    typ TEXT,                      -- movie | show
    items INTEGER DEFAULT 0,
    created_by INTEGER,
    synced_at INTEGER,
    PRIMARY KEY (source, source_id, server, section)
);
"""
SOURCES = ("lista", "serie", "swipe")
SWIPE_KEEP = 3 * 24 * 3600
_locks = {}


class CollError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def init():
    conn = db.connect()
    conn.executescript(SCHEMA)
    conn.commit()


def can_use(user_row):
    """Administratörer och konton med behörigheten Plex-samlingar."""
    if not user_row:
        return False
    return bool(user_row["is_admin"] or ("plex_coll" in user_row.keys() and user_row["plex_coll"]))


def set_perm(user_id, on):
    conn = db.connect()
    conn.execute("UPDATE users SET plex_coll=? WHERE id=?", (1 if on else 0, user_id))
    conn.commit()


# ------------------------------------------------------------------ källor

def _source(source, sid, user_row):
    """(namn, [titel-id i ordning]) för källan, eller CollError om den inte finns eller inte får skickas."""
    uid = user_row["id"]
    if source == "lista":
        r = userlists._row(int(sid)) if str(sid).isdigit() and userlists.is_user_list(int(sid)) else None
        if not r or (r["user_id"] != uid and not (r["shared"] and user_row["is_admin"])):
            raise CollError("Bara den som äger listan kan skicka den till Plex.", 403 if r else 404)
        ids = [x[0] for x in db.connect().execute(
            "SELECT movie_id FROM user_list_movies WHERE list_id=? ORDER BY rank", (r["id"],))]
        return r["name"], ids
    if source == "serie":
        d = explore.franchise(int(sid), uid)
        if not d:
            raise CollError("Filmserien finns inte.", 404)
        return "🏁 " + d["name"], [x["id"] for x in d["items"]]
    if source == "swipe":
        s = swipe.get_session(str(sid))
        if not s:
            raise CollError("Filmvalet finns inte eller har gått ut.", 404)
        conn = db.connect()
        if not conn.execute("SELECT 1 FROM swipe_members WHERE code=? AND user_id=?", (s["code"], uid)).fetchone() \
                and not user_row["is_admin"]:
            raise CollError("Du är inte med i det här filmvalet.", 403)
        st = swipe.state(s["code"], uid, lambda deck: [])
        ids = list(st["matches"]) + list(st["almost"])
        if s["winner"]:
            ids = [s["winner"]] + [i for i in ids if i != s["winner"]]
        if not ids:          # ingen gemensam match än: ta de titlar som fått flest ja
            yc = st["yes_count"]
            ids = sorted((int(k) for k, v in yc.items() if v), key=lambda k: -yc[str(k)])[:10]
        title = s["title"] or "Filmval tillsammans"
        return "🍿 " + title + " (" + s["code"] + ")", ids
    raise CollError("Okänd källa.", 404)


def _rating_keys(ids):
    conn = db.connect()
    rks = {r[0]: r[1] for r in conn.execute(
        "SELECT tmdb_id, rating_key FROM plex_library WHERE tmdb_id IN (%s)" % ",".join(str(int(i)) for i in ids))} \
        if ids else {}
    return [(i, rks[i]) for i in ids if i in rks]


def status(source, sid):
    rows = db.connect().execute("SELECT * FROM plex_collections WHERE source=? AND source_id=?",
                                (source, str(sid))).fetchall()
    if not rows:
        return {"sent": False}
    links = []
    for r in rows:
        srv = plex.SECOND if r["server"] == "s2:" else plex.PRIMARY
        if srv.mid:
            links.append({"typ": r["typ"], "url": "https://app.plex.tv/desktop/#!/server/%s/details?key=%s"
                          % (srv.mid, quote("/library/collections/" + r["coll_rk"], safe=""))})
    return {"sent": True, "synced_at": max(r["synced_at"] or 0 for r in rows),
            "items": sum(r["items"] or 0 for r in rows), "collections": len(rows), "title": rows[0]["title"],
            "links": links}


# ------------------------------------------------------------------ Plex

async def _sections_of(c, srv, raw_rks):
    """{rk: (section, typ)} via /library/metadata/a,b,c (i omgångar om 50)."""
    out = {}
    for i in range(0, len(raw_rks), 50):
        part = raw_rks[i:i + 50]
        r = await c.get(f"{srv.url}/library/metadata/{','.join(part)}", headers=plex._headers(srv.token))
        if r.status_code == 404:
            continue
        r.raise_for_status()
        for m in r.json().get("MediaContainer", {}).get("Metadata", []) or []:
            if m.get("librarySectionID") is not None and m.get("type") in ("movie", "show"):
                out[str(m["ratingKey"])] = (str(m["librarySectionID"]), m["type"])
    return out


def _uri(mid, rks):
    return f"server://{mid}/com.plexapp.plugins.library/library/metadata/{','.join(rks)}"


async def _exists(c, srv, coll):
    r = await c.get(f"{srv.url}/library/collections/{coll}/children", headers=plex._headers(srv.token))
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return [str(m["ratingKey"]) for m in r.json().get("MediaContainer", {}).get("Metadata", []) or []]


async def _sync_group(c, srv, mid, section, typ, title, rks, old):
    """Skapar eller uppdaterar samlingen så att den innehåller rks i den ordningen. Returnerar samlingens id."""
    h = plex._headers(srv.token)
    coll, have = None, None
    if old:
        have = await _exists(c, srv, old["coll_rk"])
        if have is not None:
            coll = old["coll_rk"]
    if coll is None:
        r = await c.post(f"{srv.url}/library/collections", headers=h,
                         params={"type": 1 if typ == "movie" else 2, "title": title, "smart": 0,
                                 "sectionId": section, "uri": _uri(mid, rks)})
        r.raise_for_status()
        coll = str(r.json()["MediaContainer"]["Metadata"][0]["ratingKey"])
        have = list(rks)
    else:
        add = [k for k in rks if k not in have]
        if add:
            (await c.put(f"{srv.url}/library/collections/{coll}/items", headers=h,
                         params={"uri": _uri(mid, add)})).raise_for_status()
        for k in have:
            if k not in rks:
                (await c.delete(f"{srv.url}/library/collections/{coll}/items/{k}", headers=h)).raise_for_status()
        if old["title"] != title:
            (await c.put(f"{srv.url}/library/sections/{section}/all", headers=h,
                         params={"type": 18, "id": coll, "title.value": title, "title.locked": 1})).raise_for_status()
    # Anpassad ordning (samma som listan) och en kort beskrivning
    (await c.put(f"{srv.url}/library/metadata/{coll}/prefs", headers=h, params={"collectionSort": 2})).raise_for_status()
    prev = None
    for k in rks:
        p = {"after": prev} if prev else {}
        (await c.put(f"{srv.url}/library/collections/{coll}/items/{k}/move", headers=h, params=p)).raise_for_status()
        prev = k
    try:
        await c.put(f"{srv.url}/library/sections/{section}/all", headers=h,
                    params={"type": 18, "id": coll, "summary.value": "Skapad i Filmkväll.", "summary.locked": 1})
    except httpx.HTTPError:
        pass
    return coll


async def _delete(c, row):
    srv = plex.SECOND if row["server"] == "s2:" else plex.PRIMARY
    if not (srv.url and srv.token):
        return
    r = await c.delete(f"{srv.url}/library/collections/{row['coll_rk']}", headers=plex._headers(srv.token))
    if r.status_code not in (200, 204, 404):
        r.raise_for_status()


async def send(source, sid, user_row):
    """Skicka (eller uppdatera) källan som samling(ar) i Plex."""
    if source not in SOURCES:
        raise CollError("Okänd källa.", 404)
    if not can_use(user_row):
        raise CollError("Du har inte behörighet att skapa samlingar i Plex.", 403)
    if not plex.configured():
        raise CollError("Plex är inte inställt.", 400)
    title, ids = _source(source, sid, user_row)
    found = _rating_keys(ids)
    if not found:
        raise CollError("Inget av det här finns i Plex än.", 400)
    key = (source, str(sid))
    lock = _locks.setdefault(key, asyncio.Lock())
    async with lock:
        conn = db.connect()
        old = {(r["server"], r["section"]): r for r in conn.execute(
            "SELECT * FROM plex_collections WHERE source=? AND source_id=?", key)}
        groups = {}           # (server, section) -> {"typ", "rks"}
        async with plex.lan_client(timeout=30) as c:
            by_srv = {}
            for _mid, rk in found:
                srv, raw = plex.split(rk)
                if srv:
                    by_srv.setdefault(srv.prefix, (srv, []))[1].append(raw)
            for prefix, (srv, raws) in by_srv.items():
                mid = await plex.server_identity(srv)
                secs = await _sections_of(c, srv, raws)
                for raw in raws:
                    if raw in secs:
                        sec, typ = secs[raw]
                        g = groups.setdefault((prefix, sec), {"srv": srv, "mid": mid, "typ": typ, "rks": []})
                        if raw not in g["rks"]:
                            g["rks"].append(raw)
            if not groups:
                raise CollError("Titlarna hittades inte i Plex-biblioteken. Prova igen efter nästa synk.", 400)
            now = int(time.time())
            for (prefix, sec), g in groups.items():
                coll = await _sync_group(c, g["srv"], g["mid"], sec, g["typ"], title, g["rks"], old.get((prefix, sec)))
                conn.execute("""INSERT INTO plex_collections(source,source_id,server,section,coll_rk,title,typ,items,created_by,synced_at)
                                VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(source,source_id,server,section) DO UPDATE SET
                                coll_rk=excluded.coll_rk, title=excluded.title, typ=excluded.typ, items=excluded.items, synced_at=excluded.synced_at""",
                             (source, str(sid), prefix, sec, coll, title, g["typ"], len(g["rks"]), user_row["id"], now))
            for k, r in old.items():          # bibliotek som inte längre har något från listan
                if k not in groups:
                    await _delete(c, r)
                    conn.execute("DELETE FROM plex_collections WHERE source=? AND source_id=? AND server=? AND section=?",
                                 (source, str(sid), k[0], k[1]))
        conn.commit()
    d = status(source, sid)
    d["missing"] = len(ids) - len(found)
    return d


async def remove(source, sid, user_row):
    if not can_use(user_row):
        raise CollError("Du har inte behörighet att ändra samlingar i Plex.", 403)
    _source(source, sid, user_row)          # samma behörighetskontroll som när den skickades
    conn = db.connect()
    rows = conn.execute("SELECT * FROM plex_collections WHERE source=? AND source_id=?", (source, str(sid))).fetchall()
    async with plex.lan_client(timeout=30) as c:
        for r in rows:
            await _delete(c, r)
    conn.execute("DELETE FROM plex_collections WHERE source=? AND source_id=?", (source, str(sid)))
    conn.commit()
    return {"sent": False}


def forget(source, sid):
    """Listan togs bort här: ta bort samlingen i Plex i bakgrunden."""
    rows = db.connect().execute("SELECT * FROM plex_collections WHERE source=? AND source_id=?",
                                (source, str(sid))).fetchall()
    if not rows:
        return None

    async def run():
        async with plex.lan_client(timeout=30) as c:
            for r in rows:
                try:
                    await _delete(c, r)
                except httpx.HTTPError as e:
                    log.info("Kunde inte ta bort samlingen %s i Plex: %s", r["coll_rk"], e)
        conn = db.connect()
        conn.execute("DELETE FROM plex_collections WHERE source=? AND source_id=?", (source, str(sid)))
        conn.commit()
    return run()


async def cleanup():
    """Samlingar från gemensamt filmval tas bort efter SWIPE_KEEP sekunder."""
    rows = db.connect().execute("SELECT * FROM plex_collections WHERE source='swipe' AND synced_at < ?",
                                (int(time.time()) - SWIPE_KEEP,)).fetchall()
    if not rows:
        return
    async with plex.lan_client(timeout=30) as c:
        for r in rows:
            try:
                await _delete(c, r)
            except httpx.HTTPError as e:
                log.info("Kunde inte ta bort samlingen %s i Plex: %s", r["coll_rk"], e)
                continue
            conn = db.connect()
            conn.execute("DELETE FROM plex_collections WHERE source=? AND source_id=? AND server=? AND section=?",
                         (r["source"], r["source_id"], r["server"], r["section"]))
            conn.commit()
