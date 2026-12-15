"""Mest önskat: användare röstar på titlar som någon redan har önskat men som inte finns i Plex än.

En röst kostar inte av veckogränsen. Den som önskade räknas som första rösten.
Vanliga användare ser bara antal röster; admin ser även vilka som röstat.
"""
import time

from . import db
from .serializers import poster_url

# Önskningar som fortfarande väntar (allt utom klara och nekade)
_OPEN = "r.status NOT IN ('available','declined') AND r.movie_id NOT IN (SELECT tmdb_id FROM plex_library)"


def _open_ids(conn, mid=None):
    sql = f"SELECT DISTINCT r.movie_id FROM requests r WHERE {_OPEN}" + (" AND r.movie_id=?" if mid else "")
    return {x[0] for x in conn.execute(sql, (mid,) if mid else ())}


def is_open(mid):
    return bool(_open_ids(db.connect(), mid))


def _supporters(conn, ids):
    """movie_id -> {user_id: (username, tid, 'request'|'vote')}: önskare först, sedan röster."""
    out = {i: {} for i in ids}
    if not ids:
        return out
    ph = ",".join("?" * len(ids))
    for r in conn.execute(f"""SELECT r.movie_id, r.user_id, u.username, CAST(strftime('%s', r.created_at) AS INTEGER) t
                              FROM requests r JOIN users u ON u.id=r.user_id
                              WHERE {_OPEN} AND r.movie_id IN ({ph})""", list(ids)):
        out[r["movie_id"]][r["user_id"]] = (r["username"], r["t"], "request")
    for v in conn.execute(f"""SELECT v.movie_id, v.user_id, u.username, v.created_at t FROM request_votes v
                              JOIN users u ON u.id=v.user_id WHERE v.movie_id IN ({ph})""", list(ids)):
        out[v["movie_id"]].setdefault(v["user_id"], (v["username"], v["t"], "vote"))
    return out


def summary(user_row, mid):
    """Till titelsidan: {votes, voted, requested} om titeln har en öppen önskan, annars None."""
    conn = db.connect()
    if not _open_ids(conn, mid):
        return None
    sup = _supporters(conn, [mid])[mid]
    me = sup.get(user_row["id"]) if user_row else None
    return {"votes": len(sup), "voted": bool(me and me[2] == "vote"), "requested": bool(me and me[2] == "request")}


def listing(user_row):
    conn = db.connect()
    ids = sorted(_open_ids(conn))
    sup = _supporters(conn, ids)
    if not ids:
        return {"items": [], "is_admin": bool(user_row["is_admin"])}
    ph = ",".join("?" * len(ids))
    movies = {m["id"]: m for m in conn.execute(
        f"SELECT id, title, year, poster_path, media_type FROM movies WHERE id IN ({ph})", ids)}
    status = {}
    for r in conn.execute(f"SELECT movie_id, status FROM requests r WHERE {_OPEN} AND r.movie_id IN ({ph}) "
                          "ORDER BY created_at", ids):
        # Den mest framskridna statusen vinner (godkänd före väntar före misslyckad)
        rank = {"approved": 3, "sent": 3, "watchlist": 2, "pending": 2, "failed": 1}
        if rank.get(r["status"], 0) >= rank.get(status.get(r["movie_id"]), -1):
            status[r["movie_id"]] = r["status"]
    admin = bool(user_row["is_admin"])
    items = []
    for mid in ids:
        m = movies.get(mid)
        if not m:
            continue
        s = sup[mid]
        me = s.get(user_row["id"])
        since = min((x[1] for x in s.values() if x[1]), default=None)
        it = {"movie_id": mid, "title": m["title"], "year": m["year"],
              "poster_url": poster_url(m["poster_path"], "w185"),
              "media_type": m["media_type"] or ("tv" if mid > db.TV_OFFSET else "movie"),
              "votes": len(s), "voted": bool(me and me[2] == "vote"), "requested": bool(me and me[2] == "request"),
              "status": status.get(mid, "pending"), "since": since}
        if admin:
            it["supporters"] = [{"username": x[0], "kind": x[2], "at": x[1]}
                                for x in sorted(s.values(), key=lambda x: (x[2] != "request", x[1] or 0))]
        items.append(it)
    items.sort(key=lambda i: (-i["votes"], i["since"] or 0))
    return {"items": items, "is_admin": admin}


def vote(user_row, mid, on=True):
    """Röstar (on=True) eller tar tillbaka rösten. Returnerar (ok, felmeddelande)."""
    conn = db.connect()
    if on:
        if not _open_ids(conn, mid):
            return False, "Titeln har ingen öppen önskan att rösta på."
        if conn.execute("SELECT 1 FROM requests r WHERE r.user_id=? AND r.movie_id=? AND " + _OPEN,
                        (user_row["id"], mid)).fetchone():
            return False, "Du har redan önskat den här, så din röst räknas redan."
        conn.execute("INSERT OR IGNORE INTO request_votes(movie_id, user_id, created_at) VALUES(?,?,?)",
                     (mid, user_row["id"], int(time.time())))
    else:
        conn.execute("DELETE FROM request_votes WHERE movie_id=? AND user_id=?", (mid, user_row["id"]))
    conn.commit()
    return True, None


def voters(conn, mid):
    return [x[0] for x in conn.execute("SELECT user_id FROM request_votes WHERE movie_id=?", (mid,))]


def clear(conn, mid):
    conn.execute("DELETE FROM request_votes WHERE movie_id=?", (mid,))
