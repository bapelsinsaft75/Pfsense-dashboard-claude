"""Samlingar, priser och festivaler.

* Criterion (spine-nummer) och pristagare (Oscar, Golden Globes, BAFTA, Cannes, Berlin, Venedig, San Sebastián,
  Locarno, Toronto, Karlovy Vary, Sundance, Rotterdam) ligger färdiga i collections_data.json, hämtade från Wikidata.
* A24 och bokfilmatiseringar hämtas från TMDB (bolag 41077 och nyckelordet 818) och uppdateras en gång i veckan.
* Filmkort och filmsidor får märken: TSPDT- och Sight & Sound-placering, priser, A24 och Criterion-nummer.
List-id:n är desamma som frontenden frågar efter.
"""
import json
import logging
import os
import time

from . import db, tmdb_import

log = logging.getLogger("collections")
DATA = os.path.join(os.path.dirname(__file__), "collections_data.json")

OSCARS_BP, BOOKS, A24, CRITERION = 126326, 126328, 126329, 126330
TSPDT, SS = 66326, 96326
A24_COMPANY, BOOK_KEYWORD = 41077, 818
FESTIVALS_AS_CEREMONY = {"academy-awards", "golden-globes", "bafta"}

_D = {}
_M = {"t": 0}


def _data():
    if "d" not in _D:
        with open(DATA, encoding="utf8") as f:
            _D["d"] = json.load(f)
        d = _D["d"]
        _D["ev"] = {e["slug"]: e for e in d["events"]}
        _D["cat"] = {(c["event_slug"], c["slug"]): c for c in d["categories"]}
    return _D["d"]


def ensure():
    db.connect().execute("""CREATE TABLE IF NOT EXISTS movie_awards (
        movie_id INTEGER NOT NULL, event_slug TEXT NOT NULL, category_slug TEXT NOT NULL, year INTEGER,
        PRIMARY KEY (movie_id, event_slug, category_slug))""")


def _set_list(conn, lid, name, desc, pairs):
    conn.execute("INSERT OR REPLACE INTO lists(id, name, description, kind, source_id, popularity) VALUES (?,?,?,?,?,?)",
                 (lid, name, desc, "curated", None, 4000))
    conn.execute("DELETE FROM list_movies WHERE list_id=?", (lid,))
    conn.executemany("INSERT OR IGNORE INTO list_movies(list_id, movie_id, rank) VALUES (?,?,?)",
                     [(lid, mid, rank) for rank, mid in pairs])


def _write_static(conn):
    d = _data()
    ensure()
    conn.execute("DELETE FROM movie_awards")
    conn.executemany("INSERT OR IGNORE INTO movie_awards(movie_id, event_slug, category_slug, year) VALUES (?,?,?,?)",
                     [(t, e, c, y) for e, c, t, y in d["winners"]])
    _set_list(conn, CRITERION, "The Criterion Collection", "Filmer i Criterion Collection, i spine-ordning.",
              [(sp, t) for sp, t in d["criterion"]])
    bp = sorted([(y or 0, t) for e, c, t, y in d["winners"] if (e, c) == ("academy-awards", "best-picture")], reverse=True)
    _set_list(conn, OSCARS_BP, "Oscars: Best Picture", "Alla vinnare av Oscar för bästa film, nyast först.",
              [(i + 1, t) for i, (_, t) in enumerate(bp)])
    conn.commit()
    _M["t"] = 0


async def _discover(t, **params):
    ids, page = [], 1
    while page <= params.pop("_max", 40):
        r = await t.get("/discover/movie", page=page, include_adult="false", **params)
        if not r:
            break
        ids += [m["id"] for m in r.get("results") or [] if not m.get("adult")]
        if page >= (r.get("total_pages") or 1):
            break
        page += 1
    return ids


async def _tmdb_lists(conn):
    t = tmdb_import.Tmdb()
    try:
        a24 = await _discover(t, with_companies=A24_COMPANY, sort_by="primary_release_date.desc", _max=25)
        books = await _discover(t, with_keywords=BOOK_KEYWORD, sort_by="vote_count.desc", _max=40)
        await tmdb_import.import_ids(t, list(dict.fromkeys(a24 + books)), conn)
    finally:
        await t.close()
    _set_list(conn, A24, "A24", "Filmer från studion A24.", [(i + 1, m) for i, m in enumerate(a24)])
    _set_list(conn, BOOKS, "Book Adaptations", "Filmer baserade på böcker, de mest kända först.",
              [(i + 1, m) for i, m in enumerate(books)])
    conn.commit()
    _M["t"] = 0


async def sync():
    conn = db.connect()
    d = _data()
    if db.get_meta("collections_version") != d["version"]:
        _write_static(conn)
    if not tmdb_import.configured():
        return
    ids = sorted({t for _, _, t, _ in d["winners"]} | {t for _, t in d["criterion"]})
    have = {r[0] for r in conn.execute("SELECT id FROM movies")}
    missing = [i for i in ids if i not in have]
    if missing:
        log.info("Samlingar/priser: hämtar %d filmer från TMDB", len(missing))
        t = tmdb_import.Tmdb()
        try:
            await tmdb_import.import_ids(t, missing, conn)
        except (Exception, SystemExit) as ex:  # noqa: BLE001
            log.warning("Samlingar: TMDB-hämtning avbröts: %s", ex)
            return
        finally:
            await t.close()
    db.set_meta("collections_version", d["version"])
    last = float(db.get_meta("collections_tmdb_at") or 0)
    if time.time() - last > 7 * 86400 or not conn.execute("SELECT 1 FROM list_movies WHERE list_id=?", (A24,)).fetchone():
        try:
            await _tmdb_lists(conn)
            db.set_meta("collections_tmdb_at", str(time.time()))
        except (Exception, SystemExit) as ex:  # noqa: BLE001
            log.warning("A24/bokfilmatiseringar: %s", ex)
    _M["t"] = 0
    log.info("Samlingar och priser klara")


# ------------------------------------------------------------------ uppslag för kort och filmsidor

def _maps():
    if time.time() - _M["t"] < 600:
        return _M
    _data()
    ensure()
    conn = db.connect()
    aw = {}
    for r in conn.execute("SELECT movie_id, event_slug, category_slug, year FROM movie_awards"):
        aw.setdefault(r[0], []).append((r[1], r[2], r[3]))
    ranks = {}
    for lid, key in ((TSPDT, "TSPDT"), (SS, "S&S")):
        for mid, rank in conn.execute("SELECT movie_id, rank FROM list_movies WHERE list_id=?", (lid,)):
            ranks.setdefault(mid, {})[key] = rank
    crit = dict(conn.execute("SELECT movie_id, rank FROM list_movies WHERE list_id=?", (CRITERION,)).fetchall())
    a24 = {r[0] for r in conn.execute("SELECT movie_id FROM list_movies WHERE list_id=?", (A24,))}
    _M.update(t=time.time(), aw=aw, ranks=ranks, crit=crit, a24=a24)
    return _M


def _cat_name(ev, cat):
    c = _D["cat"].get((ev, cat))
    return c["name"] if c else cat


def _ev_name(ev):
    e = _D["ev"].get(ev)
    return "Oscars" if ev == "academy-awards" else (e["name"] if e else ev)


def card_extras(mid):
    m = _maps()
    out = {}
    wins = sorted(m["aw"].get(mid, []), key=lambda w: (_D["ev"].get(w[0], {}).get("prestige_tier", 9),
                                                        _D["cat"].get((w[0], w[1]), {}).get("prestige_rank", 9)))
    if wins:
        out["award_badges"] = [{"event_slug": e, "event_name": _ev_name(e), "category_slug": c, "label": _cat_name(e, c),
                                "entity_type": "award_ceremony" if e in FESTIVALS_AS_CEREMONY else "selection_event"}
                               for e, c, _ in wins[:3]]
        out["won_oscar_best_picture"] = any(e == "academy-awards" and c == "best-picture" for e, c, _ in wins)
    r = m["ranks"].get(mid)
    if r:
        out["cinephile_extra_info"] = ", ".join("%s:%d" % (k, r[k]) for k in ("TSPDT", "S&S") if k in r)
    if mid in m["crit"]:
        out["criterion_spine"] = m["crit"][mid]
    if mid in m["a24"]:
        out["is_a24"] = True
    return out


def detail_awards(mid):
    _maps()
    return [{"event_slug": e, "event_name": _D["ev"].get(e, {}).get("name", e),
             "entity_type": "award_ceremony" if e in FESTIVALS_AS_CEREMONY else "festival",
             "category_slug": c, "category_name": _cat_name(e, c), "category_kind": "film",
             "edition_year": y, "year": y, "won": True, "result_label": "Won", "person_name": None}
            for e, c, y in _maps()["aw"].get(mid, [])]


# ------------------------------------------------------------------ API: /awards/events och /awards/categories

def _counts():
    ensure()
    return {(r[0], r[1]): r[2] for r in db.connect().execute(
        """SELECT a.event_slug, a.category_slug, COUNT(*) FROM movie_awards a JOIN movies m ON m.id=a.movie_id
           GROUP BY a.event_slug, a.category_slug""")}


def events(with_results=True):
    d, n = _data(), _counts()
    out = []
    for e in d["events"]:
        total = sum(v for (ev, _), v in n.items() if ev == e["slug"])
        if with_results and not total:
            continue
        out.append({"slug": e["slug"], "name": e["name"], "prestige_tier": e["prestige_tier"],
                    "entity_type": "award_ceremony" if e["slug"] in FESTIVALS_AS_CEREMONY else "festival",
                    "film_count": total, "has_results": bool(total)})
    return out


def categories(event_slug=None, with_results=True):
    d, n = _data(), _counts()
    out = []
    for c in d["categories"]:
        if event_slug and c["event_slug"] != event_slug:
            continue
        cnt = n.get((c["event_slug"], c["slug"]), 0)
        if with_results and not cnt:
            continue
        out.append({"slug": c["slug"], "name": c["name"], "event_slug": c["event_slug"],
                    "event_name": _D["ev"][c["event_slug"]]["name"], "category_kind": "film",
                    "prestige_rank": c["prestige_rank"], "prestige_tier": _D["ev"][c["event_slug"]]["prestige_tier"],
                    "film_count": cnt})
    return out


def search_where(events_param, cats_param):
    """SQL-villkor för /movies?award_events=…&award_categories=event/kategori (vi har bara vinnare)."""
    def items(v):
        if not v:
            return []
        if isinstance(v, (list, tuple)):
            return [str(x).strip() for x in v if str(x).strip()]
        return [x.strip() for x in str(v).split(",") if x.strip()]
    evs = [e for e in items(events_param) if "/" not in e and ":" not in e] + \
          [e.split(":", 1)[1] for e in items(events_param) if ":" in e]
    cats = [c for c in items(cats_param) + items(events_param) if "/" in c]
    if not evs and not cats:
        return None, []
    ensure()
    parts, args = [], []
    cat_events = {c.split("/", 1)[0] for c in cats}
    for c in cats:
        e, k = c.split("/", 1)
        parts.append("(a.event_slug=? AND a.category_slug=?)")
        args += [e, k]
    for e in evs:
        if e not in cat_events:
            parts.append("a.event_slug=?")
            args.append(e)
    return "m.id IN (SELECT a.movie_id FROM movie_awards a WHERE %s)" % " OR ".join(parts), args
