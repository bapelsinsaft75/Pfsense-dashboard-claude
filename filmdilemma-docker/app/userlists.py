"""Egna listor: användarna gör egna listor med filmer och serier ("Julfilmer med barnen").

En lista är antingen privat (bara ägaren) eller delad med alla på Filmkväll. Listorna har egna id:n
från BASE och uppåt, så att de kan öppnas som vanliga listor (/lists/{id} och /movies?list_id=…) utan
att krocka med de automatiska listorna, som byggs om och raderas av TMDB-importen.
"""
import time

from . import db
from .serializers import poster_url

BASE = 500_000_000          # publika id:n: BASE + user_lists.id (under db.TV_OFFSET)
MAX_LISTS = 100             # per användare
MAX_ITEMS = 1000            # per lista
MAX_NAME = 80
MAX_DESC = 500

SCHEMA = """
CREATE TABLE IF NOT EXISTS user_lists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    description TEXT,
    shared INTEGER DEFAULT 0,      -- 0 = bara ägaren, 1 = alla på Filmkväll
    created_at INTEGER,
    updated_at INTEGER
);
CREATE INDEX IF NOT EXISTS ix_ul_user ON user_lists(user_id);
CREATE TABLE IF NOT EXISTS user_list_movies (
    list_id INTEGER NOT NULL,      -- user_lists.id (inte det publika id:t)
    movie_id INTEGER NOT NULL,
    rank INTEGER,
    added_at INTEGER,
    PRIMARY KEY (list_id, movie_id)
);
CREATE INDEX IF NOT EXISTS ix_ulm_movie ON user_list_movies(movie_id);
"""


class ListError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def init():
    conn = db.connect()
    conn.executescript(SCHEMA)
    conn.commit()


def is_user_list(public_id):
    try:
        return int(public_id) > BASE
    except (TypeError, ValueError):
        return False


def _row(public_id):
    if not is_user_list(public_id):
        return None
    return db.connect().execute("SELECT * FROM user_lists WHERE id=?", (int(public_id) - BASE,)).fetchone()


def can_view(public_id, user_id):
    r = _row(public_id)
    return bool(r and user_id and (r["user_id"] == user_id or r["shared"]))


def _owned(public_id, user_id):
    r = _row(public_id)
    if not r or not (r["user_id"] == user_id or r["shared"]):
        raise ListError("Listan finns inte.", 404)
    if r["user_id"] != user_id:
        raise ListError("Bara den som gjort listan kan ändra den.", 403)
    return r


def _clean_name(name):
    name = " ".join(str(name or "").split())[:MAX_NAME]
    if not name:
        raise ListError("Ge listan ett namn.")
    return name


def _clean_desc(desc):
    return str(desc or "").strip()[:MAX_DESC] or None


def _plex_ids(conn):
    return {r[0] for r in conn.execute("SELECT tmdb_id FROM plex_library")}


def _summary(conn, r, plex, user_id):
    rows = conn.execute("""SELECT m.id, m.title, m.poster_path FROM user_list_movies ul JOIN movies m ON m.id=ul.movie_id
        WHERE ul.list_id=? ORDER BY ul.rank""", (r["id"],)).fetchall()
    d = {"id": BASE + r["id"], "name": r["name"], "description": r["description"] or "",
         "shared": bool(r["shared"]), "mine": r["user_id"] == user_id,
         "count": len(rows), "plex_count": sum(1 for x in rows if x["id"] in plex),
         "previews": [poster_url(x["poster_path"], "w185") for x in rows if x["poster_path"]][:3],
         "updated_at": r["updated_at"]}
    if r["user_id"] != user_id:
        o = conn.execute("SELECT username FROM users WHERE id=?", (r["user_id"],)).fetchone()
        d["owner"] = o["username"] if o else "?"
    return d


def overview(user_id):
    conn = db.connect()
    plex = _plex_ids(conn)
    mine = conn.execute("SELECT * FROM user_lists WHERE user_id=? ORDER BY updated_at DESC, id DESC", (user_id,)).fetchall()
    shared = conn.execute("""SELECT l.* FROM user_lists l JOIN users u ON u.id=l.user_id
        WHERE l.shared=1 AND l.user_id != ? AND COALESCE(u.blocked,0)=0 ORDER BY l.updated_at DESC, l.id DESC""",
                          (user_id,)).fetchall()
    return {"mine": [_summary(conn, r, plex, user_id) for r in mine],
            "shared": [_summary(conn, r, plex, user_id) for r in shared],
            "max_lists": MAX_LISTS}


def detail(public_id, user_id):
    r = _row(public_id)
    if not r or not (r["user_id"] == user_id or r["shared"]):
        raise ListError("Listan finns inte.", 404)
    conn = db.connect()
    plex = _plex_ids(conn)
    d = _summary(conn, r, plex, user_id)
    rows = conn.execute("""SELECT m.id, m.title, m.year, m.poster_path FROM user_list_movies ul
        JOIN movies m ON m.id=ul.movie_id WHERE ul.list_id=? ORDER BY ul.rank""", (r["id"],)).fetchall()
    d["items"] = [{"id": x["id"], "title": x["title"], "year": x["year"], "tv": x["id"] > db.TV_OFFSET,
                   "poster": poster_url(x["poster_path"], "w185"), "on_plex": x["id"] in plex} for x in rows]
    return d


def create(user_id, name, description=None, shared=False, movie_id=None):
    conn = db.connect()
    if conn.execute("SELECT COUNT(*) FROM user_lists WHERE user_id=?", (user_id,)).fetchone()[0] >= MAX_LISTS:
        raise ListError("Du har redan %d listor. Ta bort någon först." % MAX_LISTS)
    now = int(time.time())
    cur = conn.execute("INSERT INTO user_lists(user_id,name,description,shared,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                       (user_id, _clean_name(name), _clean_desc(description), 1 if shared else 0, now, now))
    conn.commit()
    pid = BASE + cur.lastrowid
    if movie_id:
        add(pid, user_id, movie_id)
    return pid


def update(public_id, user_id, body):
    r = _owned(public_id, user_id)
    conn = db.connect()
    sets, args = [], []
    if "name" in body:
        sets.append("name=?"); args.append(_clean_name(body["name"]))
    if "description" in body:
        sets.append("description=?"); args.append(_clean_desc(body["description"]))
    if "shared" in body:
        sets.append("shared=?"); args.append(1 if body["shared"] else 0)
    order = body.get("order")
    if isinstance(order, list):
        have = {x[0] for x in conn.execute("SELECT movie_id FROM user_list_movies WHERE list_id=?", (r["id"],))}
        seen = []
        for v in order:
            try:
                v = int(v)
            except (TypeError, ValueError):
                continue
            if v in have and v not in seen:
                seen.append(v)
        seen += [m for m in sorted(have) if m not in seen]
        for i, m in enumerate(seen, 1):
            conn.execute("UPDATE user_list_movies SET rank=? WHERE list_id=? AND movie_id=?", (i, r["id"], m))
    sets.append("updated_at=?"); args.append(int(time.time()))
    conn.execute("UPDATE user_lists SET %s WHERE id=?" % ",".join(sets), (*args, r["id"]))
    conn.commit()


def delete(public_id, user_id):
    r = _owned(public_id, user_id)
    conn = db.connect()
    conn.execute("DELETE FROM user_list_movies WHERE list_id=?", (r["id"],))
    conn.execute("DELETE FROM user_lists WHERE id=?", (r["id"],))
    conn.commit()


def add(public_id, user_id, movie_id):
    r = _owned(public_id, user_id)
    conn = db.connect()
    movie_id = int(movie_id)
    if not conn.execute("SELECT 1 FROM movies WHERE id=?", (movie_id,)).fetchone():
        raise ListError("Titeln finns inte.", 404)
    if conn.execute("SELECT 1 FROM user_list_movies WHERE list_id=? AND movie_id=?", (r["id"], movie_id)).fetchone():
        return
    n, top = conn.execute("SELECT COUNT(*), COALESCE(MAX(rank),0) FROM user_list_movies WHERE list_id=?", (r["id"],)).fetchone()
    if n >= MAX_ITEMS:
        raise ListError("Listan är full (högst %d titlar)." % MAX_ITEMS)
    now = int(time.time())
    conn.execute("INSERT INTO user_list_movies(list_id,movie_id,rank,added_at) VALUES(?,?,?,?)", (r["id"], movie_id, top + 1, now))
    conn.execute("UPDATE user_lists SET updated_at=? WHERE id=?", (now, r["id"]))
    conn.commit()


def remove(public_id, user_id, movie_id):
    r = _owned(public_id, user_id)
    conn = db.connect()
    conn.execute("DELETE FROM user_list_movies WHERE list_id=? AND movie_id=?", (r["id"], int(movie_id)))
    conn.execute("UPDATE user_lists SET updated_at=? WHERE id=?", (int(time.time()), r["id"]))
    conn.commit()


def for_movie(user_id, movie_id):
    """Användarens egna listor, med markering för de som redan har titeln (rutan på filmsidan)."""
    conn = db.connect()
    rows = conn.execute("""SELECT l.id, l.name, l.shared, EXISTS(SELECT 1 FROM user_list_movies WHERE list_id=l.id AND movie_id=?) has,
        (SELECT COUNT(*) FROM user_list_movies WHERE list_id=l.id) n FROM user_lists l WHERE l.user_id=?
        ORDER BY l.updated_at DESC, l.id DESC""", (int(movie_id), user_id)).fetchall()
    return [{"id": BASE + r["id"], "name": r["name"], "shared": bool(r["shared"]), "has": bool(r["has"]), "count": r["n"]}
            for r in rows]


def api_list(public_id, user_id):
    """Listan i samma form som /api/v1/lists/{id} (appens vanliga listsida). None om den inte får visas."""
    r = _row(public_id)
    if not r or not user_id or not (r["user_id"] == user_id or r["shared"]):
        return None
    conn = db.connect()
    o = conn.execute("SELECT username FROM users WHERE id=?", (r["user_id"],)).fetchone()
    previews = [{"id": x["id"], "movie_id": x["id"], "name": x["title"], "poster_url": poster_url(x["poster_path"], "w342")}
                for x in conn.execute("""SELECT m.id, m.title, m.poster_path FROM user_list_movies ul JOIN movies m ON m.id=ul.movie_id
                    WHERE ul.list_id=? AND m.poster_path IS NOT NULL ORDER BY ul.rank LIMIT 4""", (r["id"],))]
    count = conn.execute("SELECT COUNT(*) FROM user_list_movies WHERE list_id=?", (r["id"],)).fetchone()[0]
    return {"id": BASE + r["id"], "list_id": BASE + r["id"], "name": r["name"], "final_name": r["name"],
            "description": r["description"] or ("Lista av " + o["username"] if o and r["user_id"] != user_id else ""),
            "movie_count": count, "list_kind": "user", "kind": "user", "views_count": 0,
            "for_poster_previews": previews, "is_public": bool(r["shared"]), "order_matters": True}


def search_join(list_id, user_id):
    """JOIN för /movies?list_id=… när det är en egen lista. Ger en tom träfflista om listan inte får visas."""
    if not can_view(list_id, user_id):
        return "JOIN user_list_movies lm ON 0"
    return "JOIN user_list_movies lm ON lm.movie_id=m.id AND lm.list_id=%d" % (int(list_id) - BASE)
