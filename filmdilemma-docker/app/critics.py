"""Kritikerlistor på startsidan: TSPDT Top 1000 och Sight and Sound Top 250.

Listorna ligger färdigmatchade mot TMDB i critics_lists.json (samma list-id som frontenden frågar efter).
Vid start skapas listorna och filmer som saknas i databasen hämtas från TMDB i bakgrunden.
"""
import json
import logging
import os

from . import db, tmdb_import

log = logging.getLogger("critics")
DATA = os.path.join(os.path.dirname(__file__), "critics_lists.json")


def _load():
    with open(DATA, encoding="utf8") as f:
        return json.load(f)


def _write_lists(conn, data):
    for lst in data["lists"]:
        conn.execute("INSERT OR REPLACE INTO lists(id, name, description, kind, source_id, popularity) VALUES (?,?,?,?,?,?)",
                     (lst["id"], lst["name"], lst["description"], "curated", None, 5000))
        conn.execute("DELETE FROM list_movies WHERE list_id=?", (lst["id"],))
        have = {r[0] for r in conn.execute("SELECT id FROM movies")}
        conn.executemany("INSERT OR IGNORE INTO list_movies(list_id, movie_id, rank) VALUES (?,?,?)",
                         [(lst["id"], mid, rank) for rank, mid in lst["movies"] if mid in have])
    conn.commit()


async def sync():
    data = _load()
    conn = db.connect()
    done = db.get_meta("critics_lists_version")
    ids = sorted({mid for lst in data["lists"] for _, mid in lst["movies"]})
    missing = [i for i in ids if not conn.execute("SELECT 1 FROM movies WHERE id=?", (i,)).fetchone()]
    if done == data["version"] and not missing:
        return
    _write_lists(conn, data)  # visa det som redan finns direkt
    if missing and tmdb_import.configured():
        log.info("Kritikerlistor: hämtar %d filmer från TMDB", len(missing))
        t = tmdb_import.Tmdb()
        try:
            await tmdb_import.import_ids(t, missing, conn)
        except (Exception, SystemExit) as ex:  # noqa: BLE001
            log.warning("Kritikerlistor: TMDB-hämtning avbröts: %s", ex)
        finally:
            await t.close()
        _write_lists(conn, data)
    still = [i for i in ids if not conn.execute("SELECT 1 FROM movies WHERE id=?", (i,)).fetchone()]
    if not still:
        db.set_meta("critics_lists_version", data["version"])
    log.info("Kritikerlistor klara (%d filmer saknas fortfarande)", len(still))
