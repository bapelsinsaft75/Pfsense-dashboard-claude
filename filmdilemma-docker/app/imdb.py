"""IMDb:s datafiler (https://datasets.imdbws.com, för personligt och icke-kommersiellt bruk).

Filerna läses strömmande (packas upp medan de laddas ner) så att de stora uppackade filerna aldrig
sparas på disken. Bara filmer, serier och miniserier med minst IMDB_MIN_VOTES röster sparas.
Betyg uppdateras varje natt, titlar varje vecka och svenska titlar varje månad.
"""
import asyncio
import logging
import time
import zlib

import httpx

from . import config, db

log = logging.getLogger("imdb")

BASE = "https://datasets.imdbws.com"
MIN_VOTES = int(config.env("IMDB_MIN_VOTES", "1000") or 1000)
ENABLED = (config.env("IMDB", "on") or "on").lower() not in ("0", "off", "false", "no")
KINDS = {"movie": "movie", "tvMovie": "movie", "tvSeries": "tv", "tvMiniSeries": "tv"}
STATE = {"running": False, "step": None, "error": None}


async def _lines(name):
    """Rader ur en .tsv.gz-fil hos IMDb, uppackade medan de laddas ner."""
    dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
    rest = b""
    async with httpx.AsyncClient(timeout=httpx.Timeout(60, read=300), follow_redirects=True) as c:
        async with c.stream("GET", f"{BASE}/{name}") as r:
            r.raise_for_status()
            first = True
            async for chunk in r.aiter_bytes(1 << 20):
                data = rest + dec.decompress(chunk)
                lines = data.split(b"\n")
                rest = lines.pop()
                for ln in lines:
                    if first:          # rubrikraden
                        first = False
                        continue
                    yield ln.decode("utf-8", "replace").split("\t")
            data = rest + dec.flush()
            for ln in data.split(b"\n"):
                if ln and not first:
                    yield ln.decode("utf-8", "replace").split("\t")


def _int(v):
    return int(v) if v and v != "\\N" and v.isdigit() else None


async def update_ratings():
    """title.ratings (~7 MB): betyg och röster. Returnerar {tconst: (betyg, röster)} med tillräckligt många röster."""
    out = {}
    async for row in _lines("title.ratings.tsv.gz"):
        if len(row) >= 3 and row[2].isdigit() and int(row[2]) >= MIN_VOTES:
            try:
                out[row[0]] = (float(row[1]), int(row[2]))
            except ValueError:
                pass
    return out


async def full_import():
    """Hämtar betyg och titlar (och svenska titlar om de är äldre än en månad) och ersätter tabellen."""
    STATE.update(running=True, error=None, step="betyg")
    try:
        ratings = await update_ratings()
        STATE["step"] = "titlar"
        rows = []
        async for r in _lines("title.basics.tsv.gz"):
            if len(r) < 9 or r[0] not in ratings or r[1] not in KINDS or r[4] == "1":
                continue
            rt, votes = ratings[r[0]]
            genres = r[8] if r[8] != "\\N" else ""
            rows.append((r[0], KINDS[r[1]], r[2], r[3], _int(r[5]), _int(r[7]),
                         ("," + genres + ",") if genres else "", rt, votes))
        conn = db.connect()
        old_sv = {t: sv for t, sv in conn.execute("SELECT tconst, sv_title FROM imdb_titles WHERE sv_title IS NOT NULL")}
        conn.execute("DELETE FROM imdb_titles")
        conn.executemany("""INSERT INTO imdb_titles (tconst, kind, title, original_title, year, runtime, genres, rating, votes)
                            VALUES (?,?,?,?,?,?,?,?,?)""", rows)
        conn.executemany("UPDATE imdb_titles SET sv_title=? WHERE tconst=?", [(sv, t) for t, sv in old_sv.items()])
        conn.commit()
        db.set_meta("imdb_full_at", int(time.time()))
        db.set_meta("imdb_ratings_at", int(time.time()))
        log.info("IMDb: %s titlar (minst %s röster)", len(rows), MIN_VOTES)
        if time.time() - int(db.get_meta("imdb_akas_at") or 0) > 30 * 86400:
            STATE["step"] = "svenska titlar"
            await import_swedish_titles({r[0] for r in rows})
        return len(rows)
    finally:
        STATE.update(running=False, step=None)


async def import_swedish_titles(keep):
    """title.akas (~430 MB nedladdning): svenska titlar för de sparade titlarna."""
    sv = {}
    async for r in _lines("title.akas.tsv.gz"):
        if len(r) >= 4 and r[3] == "SE" and r[0] in keep and r[2] and r[2] != "\\N":
            sv.setdefault(r[0], r[2])
    conn = db.connect()
    conn.executemany("UPDATE imdb_titles SET sv_title=? WHERE tconst=?", [(t, k) for k, t in sv.items()])
    conn.commit()
    db.set_meta("imdb_akas_at", int(time.time()))
    log.info("IMDb: %s svenska titlar", len(sv))


async def refresh_ratings_only():
    STATE.update(running=True, error=None, step="betyg")
    try:
        ratings = await update_ratings()
        conn = db.connect()
        conn.executemany("UPDATE imdb_titles SET rating=?, votes=? WHERE tconst=?",
                         [(r, v, t) for t, (r, v) in ratings.items()])
        conn.commit()
        db.set_meta("imdb_ratings_at", int(time.time()))
    finally:
        STATE.update(running=False, step=None)


def count():
    return db.connect().execute("SELECT COUNT(*) FROM imdb_titles").fetchone()[0]


def status():
    return {"enabled": ENABLED, "titles": count(), "running": STATE["running"], "step": STATE["step"],
            "error": STATE["error"], "full_at": int(db.get_meta("imdb_full_at") or 0) or None,
            "ratings_at": int(db.get_meta("imdb_ratings_at") or 0) or None, "min_votes": MIN_VOTES}


async def run_once():
    """Gör det som behövs nu: allt (första gången/varje vecka) eller bara betygen (varje dygn)."""
    if not ENABLED or STATE["running"]:
        return
    now = time.time()
    try:
        if not count() or now - int(db.get_meta("imdb_full_at") or 0) > 7 * 86400:
            await full_import()
        elif now - int(db.get_meta("imdb_ratings_at") or 0) > 86400:
            await refresh_ratings_only()
    except Exception as ex:  # noqa: BLE001
        STATE["error"] = str(ex)[:200]
        log.warning("IMDb-import misslyckades: %s", ex)


async def loop():
    await asyncio.sleep(60)          # låt sidan starta först
    while True:
        await run_once()
        await asyncio.sleep(3600)


def info(tconst):
    if not tconst:
        return None
    r = db.connect().execute("SELECT * FROM imdb_titles WHERE tconst=?", (tconst,)).fetchone()
    return dict(r) if r else None
