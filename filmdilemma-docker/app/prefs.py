"""Senast visade (synkas mellan enheter) och sparade filter på Movies/TV, per användare på servern."""
import json
import re
import time

from . import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS user_recent (
    user_id INTEGER PRIMARY KEY,
    data TEXT NOT NULL DEFAULT '[]',
    updated_at INTEGER
);
CREATE TABLE IF NOT EXISTS saved_filters (     -- filterpanelens Sparade/Spara (originalets API)
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    filters TEXT NOT NULL,
    created_at INTEGER,
    updated_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_saved_filters_user ON saved_filters(user_id);
"""
MAX_RECENT = 40
MAX_FILTERS = 50
_POSTER = re.compile(r"^https://image\.tmdb\.org/t/p/w\d{2,3}/[A-Za-z0-9_-]+\.(jpg|png)$")


class PrefError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def init():
    conn = db.connect()
    conn.executescript(SCHEMA)
    conn.commit()


# ------------------------------------------------------------------ senast visade

def _clean_item(x):
    if not isinstance(x, dict):
        return None
    try:
        mid = int(x.get("id"))
        ts = int(x.get("ts") or 0)
    except (TypeError, ValueError):
        return None
    if mid <= 0 or ts <= 0:
        return None
    name = str(x.get("name") or "")[:200]
    year = x.get("year")
    year = int(year) if isinstance(year, (int, float)) or (isinstance(year, str) and year.isdigit()) else None
    poster = x.get("poster_url")
    poster = poster if isinstance(poster, str) and _POSTER.match(poster) else None
    return {"id": mid, "name": name, "year": year, "poster_url": poster, "ts": ts}


def recent_get(user_id):
    r = db.connect().execute("SELECT data FROM user_recent WHERE user_id=?", (user_id,)).fetchone()
    try:
        return json.loads(r[0]) if r else []
    except ValueError:
        return []


def recent_merge(user_id, items):
    """Slår ihop webbläsarens lista med serverns (nyaste per titel vinner) och sparar."""
    if not isinstance(items, list):
        raise PrefError("Fel format.")
    merged = {}
    for x in recent_get(user_id) + [_clean_item(i) for i in items[:200]]:
        if x and (x["id"] not in merged or x["ts"] > merged[x["id"]]["ts"]):
            merged[x["id"]] = x
    out = sorted(merged.values(), key=lambda x: -x["ts"])[:MAX_RECENT]
    conn = db.connect()
    conn.execute("INSERT INTO user_recent(user_id,data,updated_at) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET "
                 "data=excluded.data, updated_at=excluded.updated_at", (user_id, json.dumps(out), int(time.time())))
    conn.commit()
    return out


def recent_clear(user_id):
    conn = db.connect()
    conn.execute("INSERT INTO user_recent(user_id,data,updated_at) VALUES(?,'[]',?) ON CONFLICT(user_id) DO UPDATE SET "
                 "data='[]', updated_at=excluded.updated_at", (user_id, int(time.time())))
    conn.commit()
    return []


# ------------------------------------------------------------------ sparade filter
# Filterpanelen på Movies har egna knappar Sparade/Spara som använder /api/v1/me/saved-filters/.
# Filtren sparas som de kommer (ett JSON-objekt), per användare.

def _clean_name(name):
    name = re.sub(r"\s+", " ", str(name or "")).strip()[:60]
    if not name:
        raise PrefError("Ge filtret ett namn.")
    return name


def _clean_filters(f):
    if not isinstance(f, dict):
        raise PrefError("Filtren saknas.")
    raw = json.dumps(f, ensure_ascii=False)
    if len(raw) > 20000:
        raise PrefError("Filtret är för stort.")
    return raw


def _out(r):
    try:
        f = json.loads(r["filters"])
    except ValueError:
        f = {}
    return {"id": r["id"], "name": r["name"], "filters": f,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r["created_at"] or 0)),
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r["updated_at"] or r["created_at"] or 0))}


def filters_list(user_id):
    rows = db.connect().execute("SELECT * FROM saved_filters WHERE user_id=? ORDER BY lower(name)", (user_id,)).fetchall()
    return {"available": True, "saved_filters": [_out(r) for r in rows]}


def _dupe(conn, user_id, name, not_id=0):
    return conn.execute("SELECT 1 FROM saved_filters WHERE user_id=? AND lower(name)=lower(?) AND id<>?",
                        (user_id, name, not_id)).fetchone()


def filter_create(user_id, name, filters):
    name, raw = _clean_name(name), _clean_filters(filters)
    conn = db.connect()
    if _dupe(conn, user_id, name):
        raise PrefError("Du har redan ett filter som heter så.", 409)
    if conn.execute("SELECT COUNT(*) FROM saved_filters WHERE user_id=?", (user_id,)).fetchone()[0] >= MAX_FILTERS:
        raise PrefError("Du har redan %d sparade filter. Ta bort något först." % MAX_FILTERS)
    now = int(time.time())
    cur = conn.execute("INSERT INTO saved_filters(user_id,name,filters,created_at,updated_at) VALUES(?,?,?,?,?)",
                       (user_id, name, raw, now, now))
    conn.commit()
    return _out(conn.execute("SELECT * FROM saved_filters WHERE id=?", (cur.lastrowid,)).fetchone())


def _owned(fid, user_id):
    r = db.connect().execute("SELECT * FROM saved_filters WHERE id=? AND user_id=?", (fid, user_id)).fetchone()
    if not r:
        raise PrefError("Filtret finns inte.", 404)
    return r


def filter_update(fid, user_id, body):
    _owned(fid, user_id)
    conn = db.connect()
    if body.get("name") is not None:
        name = _clean_name(body["name"])
        if _dupe(conn, user_id, name, fid):
            raise PrefError("Du har redan ett filter som heter så.", 409)
        conn.execute("UPDATE saved_filters SET name=? WHERE id=?", (name, fid))
    if body.get("filters") is not None:
        conn.execute("UPDATE saved_filters SET filters=? WHERE id=?", (_clean_filters(body["filters"]), fid))
    conn.execute("UPDATE saved_filters SET updated_at=? WHERE id=?", (int(time.time()), fid))
    conn.commit()
    return _out(conn.execute("SELECT * FROM saved_filters WHERE id=?", (fid,)).fetchone())


def filter_delete(fid, user_id):
    _owned(fid, user_id)
    conn = db.connect()
    conn.execute("DELETE FROM saved_filters WHERE id=?", (fid,))
    conn.commit()
