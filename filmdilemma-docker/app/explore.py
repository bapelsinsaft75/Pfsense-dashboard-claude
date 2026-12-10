"""Omgång 2: filmserier, maratonplanerare, jämför två titlar och topplistor.

* Filmserier bygger på TMDB:s "collections" (movies.collection_id). Hela serien (även delar som saknas på sidan)
  hämtas från TMDB en gång i veckan och sparas i tmdb_collections; saknade delar hämtas in så att de kan önskas.
* Topplistor räknas på data som redan finns: budget/intäkt och speltid från TMDB, betyg från IMDb:s datafiler,
  och sett/betyg från användarna på Filmkväll.
"""
import json
import logging
import time

from . import db, listsv, tmdb_import, userlists
from .serializers import poster_url

log = logging.getLogger("explore")

COLL_TTL = 7 * 86400

SCHEMA = """
CREATE TABLE IF NOT EXISTS tmdb_collections (
    id INTEGER PRIMARY KEY,
    name TEXT,
    parts TEXT,            -- JSON-lista med TMDB-id i utgivningsordning
    fetched_at INTEGER
);
"""


def init():
    conn = db.connect()
    conn.executescript(SCHEMA)
    conn.commit()


def _name(n):
    n = n or ""
    return n[:-len(" Collection")] if n.endswith(" Collection") else n


# ------------------------------------------------------------------ filmserier

def franchises(q="", sort="popularity", offset=0, plex_only=False, limit=40):
    conn = db.connect()
    where, args = ["m.collection_id IS NOT NULL", "m.id < ?"], [db.TV_OFFSET]
    if q:
        where.append("m.collection_name LIKE ?")
        args.append(f"%{q}%")
    order = {"count": "n DESC, pop DESC", "name": "name COLLATE NOCASE ASC", "year": "y0 DESC, pop DESC",
             "plex": "np DESC, pop DESC"}.get(sort, "pop DESC")
    having = "HAVING COUNT(*) >= 2" + (" AND np > 0" if plex_only else "")
    base = f"""SELECT m.collection_id cid, MAX(m.collection_name) name, COUNT(*) n, SUM(m.popularity) pop,
        MIN(m.year) y0, MAX(m.year) y1, SUM(CASE WHEN p.tmdb_id IS NULL THEN 0 ELSE 1 END) np
        FROM movies m LEFT JOIN plex_library p ON p.tmdb_id=m.id WHERE {' AND '.join(where)}
        GROUP BY m.collection_id {having}"""
    total = conn.execute(f"SELECT COUNT(*) FROM ({base})", args).fetchone()[0]
    rows = conn.execute(f"{base} ORDER BY {order} LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
    out = []
    for r in rows:
        cached = conn.execute("SELECT parts FROM tmdb_collections WHERE id=?", (r["cid"],)).fetchone()
        posters = [poster_url(x[0], "w185") for x in conn.execute(
            "SELECT poster_path FROM movies WHERE collection_id=? AND poster_path IS NOT NULL ORDER BY release_date LIMIT 3",
            (r["cid"],))]
        out.append({"id": r["cid"], "name": _name(r["name"]), "count": len(json.loads(cached[0])) if cached else r["n"],
                    "local": r["n"], "plex_count": r["np"], "years": [r["y0"], r["y1"]], "posters": posters})
    return {"items": out, "total": total, "more": offset + len(out) < total}


async def _fetch_collection(cid):
    """Hämtar serien från TMDB (högst en gång i veckan) och tar in delar som saknas på sidan."""
    conn = db.connect()
    row = conn.execute("SELECT * FROM tmdb_collections WHERE id=?", (cid,)).fetchone()
    if row and time.time() - (row["fetched_at"] or 0) < COLL_TTL:
        return
    if not tmdb_import.configured():
        return
    t = tmdb_import.Tmdb()
    try:
        d = await t.get(f"/collection/{cid}", language=tmdb_import.LANGUAGE)
        if not d:
            return
        parts = [p for p in d.get("parts") or [] if not p.get("adult")]
        parts.sort(key=lambda p: (p.get("release_date") or "9999", p.get("id")))
        ids = [p["id"] for p in parts]
        if ids:
            await tmdb_import.import_ids(t, ids, conn)
        conn.execute("INSERT OR REPLACE INTO tmdb_collections(id,name,parts,fetched_at) VALUES(?,?,?,?)",
                     (cid, d.get("name"), json.dumps(ids), int(time.time())))
        conn.commit()
    except (Exception, SystemExit) as ex:  # noqa: BLE001
        log.info("Filmserie %s kunde inte hämtas från TMDB: %s", cid, ex)
    finally:
        await t.close()


async def refresh_collection(cid):
    await _fetch_collection(cid)


def _items(conn, ids, user_id):
    if not ids:
        return []
    rows = {r["id"]: r for r in conn.execute(
        "SELECT id, title, year, release_date, runtime, poster_path, vote_average, vote_count FROM movies WHERE id IN (%s)"
        % ",".join(map(str, ids)))}
    plex = {r[0]: r[1] for r in conn.execute("SELECT tmdb_id, rating_key FROM plex_library WHERE tmdb_id IN (%s)"
                                            % ",".join(map(str, ids)))}
    seen, reqs = set(), {}
    if user_id:
        seen = {r[0] for r in conn.execute("SELECT movie_id FROM watched WHERE user_id=?", (user_id,))}
        reqs = {r[0]: r[1] for r in conn.execute("SELECT movie_id, status FROM requests WHERE movie_id IN (%s)"
                                                 % ",".join(map(str, ids)))}
    today = time.strftime("%Y-%m-%d")
    out = []
    for i in ids:
        r = rows.get(i)
        if not r:
            continue
        out.append({"id": i, "title": r["title"], "year": r["year"], "runtime": r["runtime"] or 0,
                    "poster": poster_url(r["poster_path"], "w342"), "rating": round(r["vote_average"], 1) if r["vote_count"] else None,
                    "released": bool(r["release_date"] and r["release_date"] <= today),
                    "release_date": r["release_date"], "on_plex": i in plex, "rating_key": plex.get(i),
                    "watched": i in seen, "requested": reqs.get(i)})
    return out


def franchise(cid, user_id):
    conn = db.connect()
    cached = conn.execute("SELECT name, parts FROM tmdb_collections WHERE id=?", (cid,)).fetchone()
    local = [r["id"] for r in conn.execute("SELECT id FROM movies WHERE collection_id=? ORDER BY COALESCE(release_date,'9999'), id",
                                           (cid,))]
    name = cached["name"] if cached else None
    if not name:
        r = conn.execute("SELECT collection_name FROM movies WHERE collection_id=? LIMIT 1", (cid,)).fetchone()
        name = r[0] if r else None
    if not name and not local:
        return None
    ids = json.loads(cached["parts"]) if cached else local
    ids += [i for i in local if i not in ids]
    items = _items(conn, ids, user_id)
    rel = [x for x in items if x["released"]]
    return {"id": cid, "name": _name(name), "title": listsv.name(name, "collection") if name else "",
            "items": items, "count": len(items), "plex_count": sum(1 for x in items if x["on_plex"]),
            "watched_count": sum(1 for x in items if x["watched"]),
            "runtime": sum(x["runtime"] for x in rel),
            "years": [min((x["year"] for x in items if x["year"]), default=None), max((x["year"] for x in items if x["year"]), default=None)]}


def movie_collection(mid):
    """Del N av M i filmserien (rutan på filmsidan)."""
    conn = db.connect()
    r = conn.execute("SELECT collection_id, collection_name FROM movies WHERE id=?", (mid,)).fetchone()
    if not r or not r["collection_id"]:
        return None
    cached = conn.execute("SELECT parts FROM tmdb_collections WHERE id=?", (r["collection_id"],)).fetchone()
    ids = json.loads(cached[0]) if cached else [x[0] for x in conn.execute(
        "SELECT id FROM movies WHERE collection_id=? ORDER BY COALESCE(release_date,'9999'), id", (r["collection_id"],))]
    if len(ids) < 2 or mid not in ids:
        return None
    return {"id": r["collection_id"], "name": _name(r["collection_name"]), "pos": ids.index(mid) + 1, "count": len(ids)}


def save_as_list(cid, user_id, shared=False):
    d = franchise(cid, user_id)
    if not d:
        raise userlists.ListError("Filmserien finns inte.", 404)
    pid = userlists.create(user_id, d["name"] + " – filmserien", None, shared)
    for it in d["items"]:
        userlists.add(pid, user_id, it["id"])
    return pid


# ------------------------------------------------------------------ maraton

def marathon(kind, ident, user_id):
    conn = db.connect()
    if kind == "serie":
        d = franchise(int(ident), user_id)
        if not d:
            return None
        return {"kind": kind, "id": d["id"], "title": d["name"], "back": "/filmserier/%d" % d["id"], "items": d["items"]}
    if kind == "lista":
        if not userlists.can_view(ident, user_id):
            return None
        d = userlists.detail(ident, user_id)
        return {"kind": kind, "id": d["id"], "title": d["name"], "back": "/lists/%d" % d["id"],
                "items": _items(conn, [x["id"] for x in d["items"]], user_id)}
    return None


# ------------------------------------------------------------------ jämför

def _imdb(conn, imdb_id):
    if not imdb_id:
        return None
    r = conn.execute("SELECT rating, votes FROM imdb_titles WHERE tconst=?", (imdb_id,)).fetchone()
    return {"rating": round(r["rating"], 1), "votes": r["votes"]} if r and r["rating"] else None


def _jl(v):
    try:
        return json.loads(v) if v else []
    except ValueError:
        return []


def compare_item(conn, mid, user_id):
    r = conn.execute("SELECT * FROM movies WHERE id=?", (mid,)).fetchone()
    if not r:
        return None
    cast = [c.get("name") for c in sorted(_jl(r["cast_json"]), key=lambda c: c.get("order", 99))[:8] if c.get("name")]
    plex = conn.execute("SELECT 1 FROM plex_library WHERE tmdb_id=?", (mid,)).fetchone()
    mine = conn.execute("SELECT rating FROM ratings WHERE user_id=? AND movie_id=?", (user_id, mid)).fetchone() if user_id else None
    seen = conn.execute("SELECT 1 FROM watched WHERE user_id=? AND movie_id=?", (user_id, mid)).fetchone() if user_id else None
    tv = mid > db.TV_OFFSET
    return {"id": mid, "tv": tv, "href": ("/tv/%d" % (mid - db.TV_OFFSET)) if tv else "/movies/%d" % mid,
            "title": r["title"], "year": r["year"], "poster": poster_url(r["poster_path"], "w342"),
            "tmdb": {"rating": round(r["vote_average"], 1), "votes": r["vote_count"]} if r["vote_count"] else None,
            "imdb": _imdb(conn, r["imdb_id"]), "runtime": r["runtime"], "budget": r["budget"] or None,
            "revenue": r["revenue"] or None, "directors": _jl(r["directors"])[:3], "cast": cast,
            "genres": _jl(r["genres"]), "keywords": [k.get("name") if isinstance(k, dict) else k for k in _jl(r["keywords"])],
            "on_plex": bool(plex), "my_rating": mine[0] if mine else None, "watched": bool(seen),
            "collection": _name(r["collection_name"]) if r["collection_name"] else None}


def compare(a, b, user_id):
    conn = db.connect()
    A = compare_item(conn, a, user_id)
    B = compare_item(conn, b, user_id) if b else None
    common = {}
    if A and B:
        for k in ("cast", "directors", "genres", "keywords"):
            sb = set(B[k])
            common[k] = [x for x in A[k] if x in sb][:8]
    for x in (A, B):
        if x:
            x.pop("keywords", None)
    return {"a": A, "b": B, "common": common}


# ------------------------------------------------------------------ topplistor

TOPLISTS = [
    ("lonsam", "Störst lönsamhet", "Intäkt delat med budget (budget minst 100 000 $)"),
    ("flopp", "Störst flopp", "Lägst intäkt i förhållande till budget (budget minst 5 miljoner $)"),
    ("kassa", "Störst intäkt", "Mest spelat på bio i hela världen"),
    ("langst", "Längst", "Längsta filmerna (minst 100 röster på TMDB)"),
    ("sedda", "Mest sedda här", "Flest personer på Filmkväll har sett"),
    ("betyg", "Högst betyg här", "Snittbetyg från Filmkvälls användare"),
    ("skillnad", "TMDB mot IMDb", "Störst skillnad mellan betyget på TMDB och IMDb"),
]


def toplist(kind, plex_only=False, limit=50):
    conn = db.connect()
    pj = " JOIN plex_library p ON p.tmdb_id=m.id" if plex_only else ""
    if kind == "lonsam":
        sql = f"""SELECT m.*, CAST(m.revenue AS REAL)/m.budget v FROM movies m{pj} WHERE m.budget >= 100000
            AND m.revenue > 0 AND m.vote_count >= 50 ORDER BY v DESC LIMIT ?"""
    elif kind == "flopp":
        sql = f"""SELECT m.*, CAST(m.revenue AS REAL)/m.budget v FROM movies m{pj} WHERE m.budget >= 5000000
            AND m.revenue >= 100000 AND m.vote_count >= 50 AND m.release_date <= date('now','-1 year') ORDER BY v ASC LIMIT ?"""
    elif kind == "kassa":
        sql = f"SELECT m.*, m.revenue v FROM movies m{pj} WHERE m.revenue > 0 ORDER BY m.revenue DESC LIMIT ?"
    elif kind == "langst":
        sql = f"""SELECT m.*, m.runtime v FROM movies m{pj} WHERE m.id < {db.TV_OFFSET} AND m.vote_count >= 100
            AND m.runtime > 0 ORDER BY m.runtime DESC LIMIT ?"""
    elif kind == "sedda":
        sql = f"""SELECT m.*, w.n v FROM (SELECT movie_id, COUNT(DISTINCT user_id) n FROM watched GROUP BY movie_id) w
            JOIN movies m ON m.id=w.movie_id{pj} ORDER BY w.n DESC, m.popularity DESC LIMIT ?"""
    elif kind == "betyg":
        sql = f"""SELECT m.*, r.a v, r.n n FROM (SELECT movie_id, AVG(rating) a, COUNT(*) n FROM ratings GROUP BY movie_id) r
            JOIN movies m ON m.id=r.movie_id{pj} ORDER BY r.a DESC, r.n DESC, m.popularity DESC LIMIT ?"""
    elif kind == "skillnad":
        sql = f"""SELECT m.*, i.rating imdb, (m.vote_average - i.rating) v FROM movies m{pj} JOIN imdb_titles i ON i.tconst=m.imdb_id
            WHERE m.vote_count >= 500 AND i.votes >= 5000 ORDER BY ABS(m.vote_average - i.rating) DESC LIMIT ?"""
    else:
        return None
    out = []
    for r in conn.execute(sql, (limit,)):
        mid = r["id"]
        tv = mid > db.TV_OFFSET
        d = {"id": mid, "title": r["title"], "year": r["year"], "poster": poster_url(r["poster_path"], "w185"),
             "href": ("/tv/%d" % (mid - db.TV_OFFSET)) if tv else "/movies/%d" % mid, "tv": tv,
             "budget": r["budget"] or None, "revenue": r["revenue"] or None, "runtime": r["runtime"],
             "tmdb": round(r["vote_average"], 1) if r["vote_count"] else None, "value": r["v"]}
        keys = r.keys()
        if "n" in keys:
            d["n"] = r["n"]
        if "imdb" in keys:
            d["imdb"] = round(r["imdb"], 1)
        out.append(d)
    return out
