"""Import av betyg, sedda titlar och bevakningslista från IMDb och Letterboxd (CSV-export).

Filen läses i minnet och sparas aldrig. Raderna matchas mot titlarna på sidan (IMDb-id, annars titel och år);
det som saknas hämtas från TMDB. Användaren ser en förhandsvisning och väljer sedan vad som ska sparas.

* IMDb: "Your ratings" (Const, Your Rating, Title, Year, Title Type) och bevakningslistan (Const, Title, …).
* Letterboxd: export-zip (ratings.csv, watched.csv, watchlist.csv) eller en av filerna. Betyg 0,5–5 blir 1–10.
"""
import asyncio
import csv
import io
import logging
import secrets
import time
import zipfile

from . import bg, db, tmdb_import

log = logging.getLogger("rating_import")

MAX_BYTES = 15 * 1024 * 1024
MAX_ROWS = 20000
JOB_TTL = 3600
_jobs = {}          # token -> jobb (bara i minnet)

IMDB_SKIP = {"tv episode", "video game", "podcast episode", "music video"}


class RatingImportError(Exception):
    pass


def _decode(raw):
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise RatingImportError("Filen gick inte att läsa som text.")


def _rows(text):
    rd = csv.DictReader(io.StringIO(text))
    if not rd.fieldnames:
        return [], set()
    heads = {h.strip().lower() for h in rd.fieldnames if h}
    out = []
    for i, r in enumerate(rd):
        if i >= MAX_ROWS:
            break
        out.append({(k or "").strip().lower(): (v or "").strip() for k, v in r.items() if k})
    return out, heads


def _year(v):
    v = (v or "")[:4]
    return int(v) if v.isdigit() else None


def _imdb(text, kind_hint):
    rows, heads = _rows(text)
    if "const" not in heads:
        raise RatingImportError("Det här ser inte ut som en export från IMDb (kolumnen Const saknas).")
    rated = "your rating" in heads
    out = []
    for r in rows:
        tt = r.get("const", "")
        if not tt.startswith("tt") or r.get("title type", "").lower() in IMDB_SKIP:
            continue
        item = {"imdb": tt, "title": r.get("title") or r.get("original title") or tt, "year": _year(r.get("year"))}
        if rated:
            try:
                v = float(r.get("your rating") or 0)
            except ValueError:
                v = 0
            if 1 <= v <= 10:
                out.append(dict(item, kind="rating", rating=v))
        else:
            out.append(dict(item, kind="watchlist"))
    return out


def _letterboxd_csv(text, kind):
    rows, heads = _rows(text)
    if "name" not in heads:
        raise RatingImportError("Det här ser inte ut som en export från Letterboxd (kolumnen Name saknas).")
    out = []
    for r in rows:
        if not r.get("name"):
            continue
        item = {"title": r["name"], "year": _year(r.get("year"))}
        if kind == "rating" or (kind is None and r.get("rating")):
            try:
                v = float(r.get("rating") or 0)
            except ValueError:
                v = 0
            if 0.5 <= v <= 5:
                out.append(dict(item, kind="rating", rating=v * 2))
            elif kind is None:
                out.append(dict(item, kind="watched"))
        else:
            out.append(dict(item, kind=kind or "watched"))
    return out


def parse(raw, source, filename=""):
    """Returnerar en lista med {kind, title, year, imdb?, rating?}."""
    fn = (filename or "").lower()
    if raw[:2] == b"PK":
        if source != "letterboxd":
            raise RatingImportError("Zip-filer går bara att importera från Letterboxd.")
        try:
            z = zipfile.ZipFile(io.BytesIO(raw))
        except zipfile.BadZipFile:
            raise RatingImportError("Zip-filen är trasig.")
        files, depth = {}, {}
        for info in z.infolist():
            parts = [x for x in info.filename.lower().split("/") if x]
            if not parts or len(parts) > 2 or info.file_size > MAX_BYTES:
                continue
            if any(x in ("deleted", "orphaned", "lists", "likes") for x in parts[:-1]):
                continue
            base = parts[-1]
            if base in ("ratings.csv", "watched.csv", "watchlist.csv") and len(parts) < depth.get(base, 9):
                files[base], depth[base] = _decode(z.read(info)), len(parts)
        if not files:
            raise RatingImportError("Hittade varken ratings.csv, watched.csv eller watchlist.csv i zip-filen.")
        out = []
        for base, kind in (("ratings.csv", "rating"), ("watched.csv", "watched"), ("watchlist.csv", "watchlist")):
            if base in files:
                out += _letterboxd_csv(files[base], kind)
        return out
    text = _decode(raw)
    if source == "imdb":
        return _imdb(text, None)
    kind = "watchlist" if "watchlist" in fn else ("watched" if "watched" in fn or "diary" in fn else None)
    return _letterboxd_csv(text, kind)


def _merge(items):
    """Samma titel kan finnas i flera filer: betyg > sett > bevakning (bevakning bara om ej sedd)."""
    by = {}
    for it in items:
        key = it.get("imdb") or (tmdb_import._norm_title(it["title"]), it.get("year"))
        cur = by.setdefault(key, {"title": it["title"], "year": it.get("year"), "imdb": it.get("imdb"),
                                  "rating": None, "watched": False, "watchlist": False})
        if it["kind"] == "rating":
            cur["rating"] = it["rating"]
            cur["watched"] = True
        elif it["kind"] == "watched":
            cur["watched"] = True
        else:
            cur["watchlist"] = True
    for v in by.values():
        if v["watched"]:
            v["watchlist"] = False
    return list(by.values())


async def _match(items, progress):
    """Sätter it["mid"] (id på sidan) för varje titel som hittas. Hämtar saknade titlar från TMDB."""
    conn = db.connect()
    norm = tmdb_import._norm_title
    # 1. Lokalt: IMDb-id, annars titel + år (filmer)
    for it in items:
        if it.get("imdb"):
            r = conn.execute("SELECT id FROM movies WHERE imdb_id=? ORDER BY id LIMIT 1", (it["imdb"],)).fetchone()
            if r:
                it["mid"] = r["id"]
        elif it["title"]:
            rows = conn.execute("""SELECT id, year FROM movies WHERE id < ? AND (title=? COLLATE NOCASE OR original_title=? COLLATE NOCASE)
                AND (? IS NULL OR year BETWEEN ?-1 AND ?+1)""", (db.TV_OFFSET, it["title"], it["title"], it["year"], it["year"], it["year"])).fetchall()
            exact = [r for r in rows if r["year"] == it["year"]]
            pick = exact if len(exact) == 1 else rows
            if len(pick) == 1:
                it["mid"] = pick[0]["id"]
        progress(1 if it.get("mid") else 0)
    rest = [it for it in items if not it.get("mid")]
    if not rest or not tmdb_import.configured():
        return
    t = tmdb_import.Tmdb()
    try:
        async def one(it):
            if it.get("imdb"):
                tid, media = await tmdb_import.find_by_external(t, "imdb", it["imdb"])
                return tid, media
            key = f"title:movie:{norm(it['title'])}:{it['year'] or ''}"
            row = conn.execute("SELECT tmdb_id FROM tmdb_find WHERE ext_key=?", (key,)).fetchone()
            if row:
                return row["tmdb_id"], "movie"
            params = {"query": it["title"], "include_adult": "false"}
            if it["year"]:
                params["year"] = it["year"]
            d = await t.get("/search/movie", **params)
            tid = None
            for m in (d or {}).get("results", [])[:5]:
                names = {norm(m.get("title")), norm(m.get("original_title"))}
                y = (m.get("release_date") or "")[:4]
                if norm(it["title"]) in names and (not it["year"] or not y or abs(int(y) - it["year"]) <= 1):
                    tid = m["id"]
                    break
            conn.execute("INSERT OR REPLACE INTO tmdb_find(ext_key,tmdb_id,media) VALUES(?,?,?)", (key, tid, "movie"))
            return tid, "movie"

        found_movies, found_tv = [], []
        for start in range(0, len(rest), 20):
            batch = rest[start:start + 20]
            res = await asyncio.gather(*(one(it) for it in batch), return_exceptions=True)
            for it, r in zip(batch, res):
                if isinstance(r, tuple) and r[0]:
                    tid, media = r
                    it["mid"] = tid + db.TV_OFFSET if media == "tv" else tid
                    (found_tv if media == "tv" else found_movies).append(tid)
                progress(0, 1)
            conn.commit()
        # Hämta titlarna som inte finns på sidan än
        if found_movies:
            await tmdb_import.import_ids(t, list(dict.fromkeys(found_movies)), conn)
        if found_tv:
            await tmdb_import.import_tv_ids(t, found_tv, conn)
        conn.commit()
        have = set()
        ids = [it["mid"] for it in rest if it.get("mid")]
        for s in range(0, len(ids), 500):
            chunk = ids[s:s + 500]
            have |= {r[0] for r in conn.execute("SELECT id FROM movies WHERE id IN (%s)" % ",".join(map(str, chunk)))}
        for it in rest:
            if it.get("mid") and it["mid"] not in have:
                it.pop("mid")
    finally:
        await t.close()


def _cleanup():
    now = time.time()
    for k in [k for k, j in _jobs.items() if now - j["created"] > JOB_TTL]:
        _jobs.pop(k, None)


def start(user_id, raw, source, filename=""):
    _cleanup()
    if source not in ("imdb", "letterboxd"):
        raise RatingImportError("Välj IMDb eller Letterboxd.")
    if any(j["user_id"] == user_id and j["status"] == "matching" for j in _jobs.values()):
        raise RatingImportError("En import håller redan på. Vänta tills den är klar.")
    items = _merge(parse(raw, source, filename))
    if not items:
        raise RatingImportError("Hittade inga titlar i filen.")
    token = secrets.token_urlsafe(12)
    job = {"user_id": user_id, "source": source, "created": time.time(), "status": "matching",
           "items": items, "total": len(items), "done": 0, "error": None}
    _jobs[token] = job

    def progress(local=0, remote=0):
        job["done"] += 1 if local or remote else 0

    async def run():
        try:
            await bg.run_isolated(_match, items, progress)
            job["status"] = "ready"
        except Exception as ex:  # noqa: BLE001
            log.exception("Importen misslyckades")
            job["status"], job["error"] = "error", "Matchningen misslyckades: %s" % ex
    bg.spawn(run())
    return token


def _job(token, user_id):
    j = _jobs.get(token)
    if not j or j["user_id"] != user_id:
        raise RatingImportError("Importen finns inte längre. Ladda upp filen igen.")
    return j


def status(token, user_id):
    j = _job(token, user_id)
    d = {"status": j["status"], "total": j["total"], "done": min(j["done"], j["total"]), "error": j["error"],
         "source": j["source"]}
    if j["status"] != "ready":
        return d
    conn = db.connect()
    items = j["items"]
    found = [it for it in items if it.get("mid")]
    mine = {r[0]: r[1] for r in conn.execute("SELECT movie_id, rating FROM ratings WHERE user_id=?", (user_id,))}
    seen = {r[0] for r in conn.execute("SELECT movie_id FROM watched WHERE user_id=?", (user_id,))}
    wl = {r[0] for r in conn.execute("SELECT movie_id FROM watchlist WHERE user_id=?", (user_id,))}
    rated = [it for it in found if it["rating"] is not None]
    d["counts"] = {
        "ratings": len(rated),
        "ratings_conflict": sum(1 for it in rated if it["mid"] in mine and mine[it["mid"]] != it["rating"]),
        "watched": sum(1 for it in found if it["watched"] and it["rating"] is None),
        "watched_new": sum(1 for it in found if it["watched"] and it["rating"] is None and it["mid"] not in seen),
        "watchlist": sum(1 for it in found if it["watchlist"]),
        "watchlist_new": sum(1 for it in found if it["watchlist"] and it["mid"] not in wl),
        "not_found": len(items) - len(found),
        "total": len(items),
    }
    d["not_found"] = [{"title": it["title"], "year": it["year"]} for it in items if not it.get("mid")][:300]
    return d


def apply(token, user_id, opts):
    j = _job(token, user_id)
    if j["status"] != "ready":
        raise RatingImportError("Matchningen är inte klar än.")
    conn = db.connect()
    overwrite = bool(opts.get("overwrite"))
    n = {"ratings": 0, "watched": 0, "watchlist": 0}
    for it in j["items"]:
        mid = it.get("mid")
        if not mid:
            continue
        if opts.get("ratings", True) and it["rating"] is not None:
            if overwrite:
                cur = conn.execute("INSERT INTO ratings(user_id,movie_id,rating) VALUES(?,?,?) ON CONFLICT(user_id,movie_id) "
                                   "DO UPDATE SET rating=excluded.rating WHERE rating != excluded.rating", (user_id, mid, it["rating"]))
            else:
                cur = conn.execute("INSERT OR IGNORE INTO ratings(user_id,movie_id,rating) VALUES(?,?,?)", (user_id, mid, it["rating"]))
            n["ratings"] += cur.rowcount
        rated = opts.get("ratings", True) and it["rating"] is not None   # betygsatta räknas alltid som sedda
        if it["watched"] and (rated or (opts.get("watched", True) and it["rating"] is None)):
            n["watched"] += conn.execute("INSERT OR IGNORE INTO watched(user_id,movie_id,source) VALUES(?,?,?)",
                                         (user_id, mid, "import")).rowcount
        if opts.get("watchlist", True) and it["watchlist"]:
            n["watchlist"] += conn.execute("INSERT OR IGNORE INTO watchlist(user_id,movie_id) VALUES(?,?)", (user_id, mid)).rowcount
    conn.commit()
    _jobs.pop(token, None)
    return n
