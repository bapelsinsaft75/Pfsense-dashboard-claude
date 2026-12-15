"""Collections på startsidan: topplistor från IMDb, TMDB och mdblist som byggs till vanliga listor (lists/list_movies).

Admin kan lägga till (med en länk till IMDb/TMDB), slå av/på, flytta och ta bort. Inställningarna ligger i meta.
"""
import asyncio
import html
import json
import logging
import random
import re
import time

from . import db, imdb, tmdb_import

log = logging.getLogger("filmdilemma.collections")

LIST_BASE = 900_000          # egna list-id:n (build_lists använder 1..N)
LIMIT = 250
DEFAULTS = [
    {"key": "imdb-top-movies", "title": "IMDb Top 250 movies", "note": "IMDb",
     "url": "https://www.imdb.com/chart/top/"},
    {"key": "tmdb-top-movies", "title": "TMDb Top rated movies", "note": "TMDb",
     "url": "https://www.themoviedb.org/movie/top-rated"},
    {"key": "imdb-top-tv", "title": "IMDb Top 250 TV shows", "note": "IMDb",
     "url": "https://www.imdb.com/chart/toptv/"},
]
# Inbyggda samlingar (byggs av awards.py/critics.py, inte av en länk). Kan slås av, flyttas och tas bort som andra.
BUILTIN = [
    {"key": "books", "title": "Bokfilmatiseringar", "note": "Filmer från böcker", "list_id": 126328, "sort": "rating"},
    {"key": "sight-and-sound", "title": "Sight & Sound", "note": "BFI:s kritikeromröstning", "list_id": 96326},
    {"key": "tspdt", "title": "TSPDT", "note": "Kritikernas 1 000 bästa", "list_id": 66326},
    {"key": "a24", "title": "A24", "note": "Studio", "list_id": 126329, "sort": "rating"},
    {"key": "criterion", "title": "Criterion", "note": "The Criterion Collection", "list_id": 126330},
]
TMDB_CHARTS = {
    "movie/top-rated": "/movie/top_rated", "movie": "/movie/popular", "movie/now-playing": "/movie/now_playing",
    "movie/upcoming": "/movie/upcoming", "tv/top-rated": "/tv/top_rated", "tv": "/tv/popular",
    "tv/airing-today": "/tv/airing_today", "tv/on-the-air": "/tv/on_the_air",
}
# Slumpade samlingar från mdblist.com/curatedlists/: byts ut en gång per dygn.
RANDOM_BASE = 899_900          # list-id för de slumpade platserna (899_901 …)
RANDOM_MAX = 6
CURATED_URL = "https://mdblist.com/curatedlists/"
_SKIP = re.compile(r"sex|porn|erot|adult|xxx|exploitation|deleted|anything", re.I)
# Används om sidan inte går att hämta
POOL_FALLBACK = [
    ("jservs7/oscar-nominees-for-best-picture", "Oscar Nominees for Best Picture"),
    ("w2dwave/psychological-thrillers", "Psychological Thrillers"),
    ("kackebob/cannes-film-festival-palme-dor", "Cannes Film Festival – Palme d'Or"),
    ("threecrow/heist-films", "Heist Films"),
    ("w2dwave/horror-slashers", "Horror Slashers"),
    ("womblechutney/surreal-psychedelic-mind-bending-films", "Surreal, Psychedelic & Mind-Bending Films"),
    ("davo1624/rotten-tomatoes-150-greatest-sci-fi-films", "Rotten Tomatoes 150 Greatest Sci-Fi Films"),
    ("davo1624/rotten-tomatoes-200-best-horror-movies-of-all-time", "Rotten Tomatoes 200 Best Horror Movies"),
    ("vancityguy/dreamworks-animation", "DreamWorks Animation"),
    ("jxduffy/david-attenborough", "David Attenborough"),
    ("andyhawks/universe-james-bond", "James Bond"),
    ("memeshal/the-100-best-dolby-atmos-movies", "The 100 Best Dolby Atmos Movies"),
    ("jewelbear/true-crime-docs-series", "True Crime Docs & Series"),
    ("marilyn65j/popular-2000s-movies", "Popular 2000s Movies"),
]
_lock = asyncio.Lock()


def parse_source(url):
    """Tolkar en länk. Returnerar (typ, värde) eller kastar ValueError med en begriplig förklaring."""
    u = (url or "").strip()
    m = re.match(r"^(?:https?://)?(?:www\.|m\.)?imdb\.com/chart/(top|toptv)/?(?:[?#].*)?$", u, re.I)
    if m:
        return "imdb", "tv" if m.group(1).lower() == "toptv" else "movie"
    m = re.match(r"^(?:https?://)?(?:www\.)?themoviedb.org/(?:[a-z]{2}-[a-z]{2}/)?(.*?)/?(?:[?#].*)?$", u, re.I)
    if m:
        path = m.group(1).lower()
        if path in TMDB_CHARTS:
            return "tmdb_chart", TMDB_CHARTS[path]
        mm = re.match(r"^list/(\d+)", path)
        if mm:
            return "tmdb_list", int(mm.group(1))
        mm = re.match(r"^collection/(\d+)", path)
        if mm:
            return "tmdb_collection", int(mm.group(1))
    m = re.match(r"^(?:https?://)?(?:www\.)?mdblist\.com/lists/([A-Za-z0-9_.-]{1,60})/([A-Za-z0-9_-]{1,160})/?(?:[?#].*)?$", u, re.I)
    if m:
        return "mdblist", "%s/%s" % (m.group(1), m.group(2))
    if re.search(r"imdb\.com/list/", u, re.I):
        raise ValueError("IMDb-listor går inte att hämta. Använd en TMDB-lista (themoviedb.org/list/…) i stället.")
    raise ValueError("Länken stöds inte. Använd IMDb Top 250 (filmer eller TV), en topplista på themoviedb.org, "
                     "en TMDB-lista (themoviedb.org/list/…), en TMDB-samling (themoviedb.org/collection/…) "
                     "eller en mdblist-lista (mdblist.com/lists/…/…).")


def config():
    raw = db.get_meta("collections")
    try:
        cfg = json.loads(raw) if raw else None
    except ValueError:
        cfg = None
    if not isinstance(cfg, dict):
        cfg = {"enabled": True, "items": [dict(d, enabled=True, list_id=LIST_BASE + i + 1)
                                          for i, d in enumerate(DEFAULTS)]}
        save(cfg)
    if not cfg.get("builtin_v1"):      # lägg till de inbyggda samlingarna en gång (borttagna kommer inte tillbaka)
        have = {i["key"] for i in cfg["items"]}
        cfg["items"] += [dict(b, enabled=True, builtin=True, url="") for b in BUILTIN if b["key"] not in have]
        cfg["builtin_v1"] = True
        save(cfg)
    if "random" not in cfg:            # slumpade mdblist-samlingar är på från början
        cfg["random"] = {"enabled": True, "count": 3}
        save(cfg)
    return cfg


def save(cfg):
    db.set_meta("collections", json.dumps(cfg, ensure_ascii=False))


def _state():
    try:
        return json.loads(db.get_meta("collections_state") or "{}")
    except ValueError:
        return {}


def _set_state(key, **kw):
    st = _state()
    st[key] = dict(st.get(key) or {}, **kw)
    db.set_meta("collections_state", json.dumps(st))


def items(include_disabled=False):
    cfg = config()
    st = _state()
    conn = db.connect()
    lids = [int(i["list_id"]) for i in cfg["items"]] or [0]
    counts = {r[0]: r[1] for r in conn.execute(
        "SELECT lm.list_id, COUNT(*) FROM list_movies lm JOIN movies m ON m.id=lm.movie_id WHERE lm.list_id IN (%s) "
        "GROUP BY lm.list_id" % ",".join(map(str, lids)))}
    out = []
    for it in cfg["items"]:
        if not include_disabled and not it.get("enabled", True):
            continue
        n = counts.get(it["list_id"], 0)
        s = st.get(it["key"]) or {}
        out.append({"key": it["key"], "title": it["title"], "note": it.get("note") or "", "url": it["url"],
                    "enabled": it.get("enabled", True), "list_id": it["list_id"], "count": n,
                    "builtin": bool(it.get("builtin")), "random": bool(it.get("random")),
                    "href": (("/movies?list_id=%d&sort_by=rating&sort_order=desc&page=1" if it.get("sort") == "rating" else
                              "/movies?list_id=%d&sort_by=list_position&sort_order=asc&page=1") % it["list_id"]) if n else None,
                    "built_at": s.get("at"), "error": s.get("error"), "building": bool(s.get("building"))})
    return out


def add(title, url, note=""):
    kind, _ = parse_source(url)
    title = (title or "").strip()[:80]
    if not title:
        raise ValueError("Ange ett namn.")
    cfg = config()
    if any(i["url"].strip().rstrip("/") == url.strip().rstrip("/") for i in cfg["items"]):
        raise ValueError("Den länken finns redan som collection.")
    used = [i["list_id"] for i in cfg["items"]] + [int(db.get_meta("collections_last_id") or LIST_BASE)]
    lid = max(used) + 1
    db.set_meta("collections_last_id", lid)
    key = "c%d" % lid
    note = (note or "").strip()[:60] or {"imdb": "IMDb", "mdblist": "mdblist"}.get(kind, "TMDb")
    cfg["items"].append({"key": key, "title": title, "note": note, "url": url.strip(), "enabled": True,
                         "list_id": lid})
    save(cfg)
    return key


def update(key, **kw):
    cfg = config()
    for it in cfg["items"]:
        if it["key"] == key:
            if "enabled" in kw:
                it["enabled"] = bool(kw["enabled"])
            if kw.get("title"):
                it["title"] = str(kw["title"]).strip()[:80]
            if "note" in kw and kw["note"] is not None:
                it["note"] = str(kw["note"]).strip()[:60]
            save(cfg)
            if "title" in kw or "note" in kw:
                conn = db.connect()
                conn.execute("UPDATE lists SET name=?, description=? WHERE id=?",
                             (it["title"], it.get("note") or "", it["list_id"]))
                conn.commit()
            return True
    return False


def remove(key):
    cfg = config()
    hit = [i for i in cfg["items"] if i["key"] == key]
    if not hit:
        return False
    cfg["items"] = [i for i in cfg["items"] if i["key"] != key]
    if hit[0].get("random"):           # en slumpad plats färre
        r = cfg.get("random") or {}
        r["count"] = max(0, int(r.get("count") or 0) - 1)
        r["enabled"] = r["count"] > 0 and r.get("enabled", True)
        cfg["random"] = r
    save(cfg)
    if hit[0].get("builtin"):          # listan används även av märken och filter – behåll den
        return True
    conn = db.connect()
    with conn:
        conn.execute("DELETE FROM list_movies WHERE list_id=?", (hit[0]["list_id"],))
        conn.execute("DELETE FROM lists WHERE id=?", (hit[0]["list_id"],))
    return True


def reorder(keys):
    cfg = config()
    pos = {k: i for i, k in enumerate(keys)}
    cfg["items"].sort(key=lambda i: pos.get(i["key"], 999))
    save(cfg)


def random_settings():
    r = config().get("random") or {}
    return {"enabled": bool(r.get("enabled")), "count": int(r.get("count") or 0),
            "at": int(db.get_meta("collections_random_at") or 0)}


def set_random(enabled=None, count=None):
    cfg = config()
    r = cfg.get("random") or {"enabled": False, "count": 3}
    if enabled is not None:
        r["enabled"] = bool(enabled)
    if count is not None:
        r["count"] = max(1, min(RANDOM_MAX, int(count)))
    cfg["random"] = r
    save(cfg)


def _parse_pool(page):
    out = []
    for m in re.finditer(r'related-list-meta__title">\s*<a href="/lists/([A-Za-z0-9_.-]{1,60}/[A-Za-z0-9_-]{1,160})/?"[^>]*>(.*?)</a>',
                         page, re.S):
        path, title = m.group(1), html.unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
        rest = page[m.end():m.end() + 3000]
        n = re.search(r"([\d,]+) items", rest)
        n = int(n.group(1).replace(",", "")) if n else 0
        if title and not _SKIP.search(path + " " + title) and (n == 0 or 10 <= n <= 1000) \
                and path not in [p for p, _ in out]:
            out.append((path, title[:80]))
    return out


async def _pool():
    """Listorna på mdblist.com/curatedlists/ (vanlig webbsida, inget API-anrop). Hämtas högst en gång i veckan."""
    try:
        saved = json.loads(db.get_meta("mdb_curated_pool") or "{}")
    except ValueError:
        saved = {}
    if saved.get("lists") and time.time() - int(saved.get("at") or 0) < 7 * 86400:
        return [tuple(x) for x in saved["lists"]]
    import httpx
    from . import list_import
    lists = []
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10), follow_redirects=True,
                                     headers={"User-Agent": list_import.UA}) as c:
            r = await c.get(CURATED_URL)
            if r.status_code == 200:
                lists = _parse_pool(r.text)
            else:
                log.warning("mdblist curatedlists: HTTP %s", r.status_code)
    except httpx.HTTPError as ex:
        log.warning("mdblist curatedlists kunde inte hämtas (%s)", type(ex).__name__)
    if len(lists) >= 5:
        db.set_meta("mdb_curated_pool", json.dumps({"at": int(time.time()), "lists": lists}, ensure_ascii=False))
        return lists
    return [tuple(x) for x in saved.get("lists") or []] or POOL_FALLBACK


async def rotate():
    """Väljer nya slumpade mdblist-listor till de slumpade platserna och bygger dem."""
    cfg = config()
    r = cfg.get("random") or {}
    want = int(r.get("count") or 0) if r.get("enabled") else 0
    slots = [i for i in cfg["items"] if i.get("random")]
    if want < len(slots):              # färre platser: ta bort de sista
        drop = slots[want:]
        cfg["items"] = [i for i in cfg["items"] if i not in drop]
        save(cfg)
        conn = db.connect()
        with conn:
            for d in drop:
                conn.execute("DELETE FROM list_movies WHERE list_id=?", (d["list_id"],))
                conn.execute("DELETE FROM lists WHERE id=?", (d["list_id"],))
        slots = slots[:want]
    db.set_meta("collections_random_at", int(time.time()))
    if not want:
        return []
    pool = await _pool()
    cfg = config()
    taken = {i["url"].rstrip("/").lower() for i in cfg["items"] if not i.get("random")}
    prev = {i["url"].rstrip("/").lower() for i in cfg["items"] if i.get("random")}
    def url(p):
        return "https://mdblist.com/lists/%s" % p
    cand = [x for x in pool if url(x[0]).lower() not in taken and url(x[0]).lower() not in prev]
    if len(cand) < want:
        cand = [x for x in pool if url(x[0]).lower() not in taken]
    pick = random.sample(cand, min(want, len(cand)))
    slots = [i for i in cfg["items"] if i.get("random")]
    used = {i["list_id"] for i in slots}
    for n, (path, title) in enumerate(pick):
        if n < len(slots):
            it = slots[n]
        else:
            lid = next(RANDOM_BASE + k for k in range(1, RANDOM_MAX + 2) if RANDOM_BASE + k not in used)
            used.add(lid)
            it = {"key": "mdbr%d" % (lid - RANDOM_BASE), "enabled": True, "random": True, "list_id": lid}
            cfg["items"].append(it)
        it.update(url=url(path), title=title, note="mdblist · slumpad")
    save(cfg)
    keys = [i["key"] for i in config()["items"] if i.get("random")]
    for k in keys:
        _set_state(k, at=0, error=None, count=0)
    await build(keys)
    return keys


def rotate_bg():
    from . import bg
    bg.spawn(rotate())


def set_section(enabled):
    cfg = config()
    cfg["enabled"] = bool(enabled)
    save(cfg)


# ------------------------------------------------------------------ bygga listorna

def _imdb_top(kind):
    """IMDb:s topplista räknad som IMDb gör: viktat betyg med minst 25 000 röster."""
    conn = db.connect()
    m = 25000
    rows = conn.execute("SELECT tconst, rating, votes FROM imdb_titles WHERE kind=? AND votes >= ? AND rating > 0",
                        (kind, m)).fetchall()
    if not rows:
        return []
    c = sum(r["rating"] for r in rows) / len(rows)
    rows = sorted(rows, key=lambda r: -((r["votes"] * r["rating"] + m * c) / (r["votes"] + m)))
    return [r["tconst"] for r in rows[:LIMIT]]


async def _from_imdb(t, kind):
    tconsts = _imdb_top(kind)
    if not tconsts:
        raise RuntimeError("IMDb-datat är inte hämtat ännu" if imdb.ENABLED else "IMDb är avstängt (IMDB=off)")
    conn = db.connect()
    have = {}
    for i in range(0, len(tconsts), 400):
        part = tconsts[i:i + 400]
        for r in conn.execute("SELECT id, imdb_id FROM movies WHERE imdb_id IN (%s)" % ",".join("?" * len(part)), part):
            have.setdefault(r["imdb_id"], r["id"])
    missing = [x for x in tconsts if x not in have]
    if missing and tmdb_import.configured():
        found = await asyncio.gather(*(tmdb_import.find_by_external(t, "imdb", x) for x in missing))
        mids = [tid for tid, media in found if tid and media == "movie"]
        tids = [tid for tid, media in found if tid and media == "tv"]
        await tmdb_import.import_titles(mids, tids)
        for x, (tid, media) in zip(missing, found):
            if tid:
                lid = tid + (db.TV_OFFSET if media == "tv" else 0)
                if conn.execute("SELECT 1 FROM movies WHERE id=?", (lid,)).fetchone():
                    have[x] = lid
    return [have[x] for x in tconsts if x in have]


async def _tmdb_pairs(t, kind, val):
    """Hämtar (tmdb-id, media) från TMDB i listans ordning."""
    pairs = []
    if kind == "tmdb_chart":
        media = "tv" if val.startswith("/tv") else "movie"
        page = 1
        while len(pairs) < LIMIT and page <= 15:
            d = await t.get(val, page=page, language=tmdb_import.LANGUAGE)
            res = (d or {}).get("results") or []
            pairs += [(r["id"], media) for r in res if not r.get("adult")]
            if page >= int((d or {}).get("total_pages") or 0):
                break
            page += 1
    elif kind == "tmdb_list":
        page = 1
        while len(pairs) < 1000 and page <= 50:
            d = await t.get(f"/list/{val}", page=page, language=tmdb_import.LANGUAGE)
            if not d:
                raise RuntimeError("TMDB-listan hittades inte (är den privat?)")
            pairs += [(r["id"], r.get("media_type") or "movie") for r in d.get("items") or []]
            if page >= int(d.get("total_pages") or 1):
                break
            page += 1
    elif kind == "tmdb_collection":
        d = await t.get(f"/collection/{val}", language=tmdb_import.LANGUAGE)
        if not d:
            raise RuntimeError("TMDB-samlingen hittades inte")
        parts = sorted(d.get("parts") or [], key=lambda p: p.get("release_date") or "9999")
        pairs = [(p["id"], "movie") for p in parts]
    return pairs[:LIMIT if kind == "tmdb_chart" else 1000]


async def _from_tmdb(t, kind, val):
    pairs = await _tmdb_pairs(t, kind, val)
    conn = db.connect()
    lids = [tid + (db.TV_OFFSET if media == "tv" else 0) for tid, media in pairs]
    have = set()
    for i in range(0, len(lids), 400):
        part = lids[i:i + 400]
        have |= {r[0] for r in conn.execute("SELECT id FROM movies WHERE id IN (%s)" % ",".join("?" * len(part)), part)}
    miss = [(tid, media) for (tid, media), lid in zip(pairs, lids) if lid not in have]
    if miss:
        await tmdb_import.import_titles([i for i, m in miss if m == "movie"], [i for i, m in miss if m == "tv"])
        have |= {r[0] for r in conn.execute("SELECT id FROM movies WHERE id IN (%s)" % ",".join("?" * len(lids)), lids)}
    out, seen = [], set()
    for lid in lids:
        if lid in have and lid not in seen:
            seen.add(lid)
            out.append(lid)
    return out


async def _from_mdblist(t, path):
    """mdblist-lista -> id:n på sidan i listans ordning. Ett API-anrop per 1000 titlar (MDBLIST_API_KEY)."""
    import httpx
    from . import list_import
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10), headers={"User-Agent": list_import.UA}) as c:
        try:
            _, _, items = await list_import._mdblist(c, path, {"fetched": 0}, with_info=False)
        except list_import.ListImportError as ex:
            raise RuntimeError(str(ex)) from None
    items = items[:1000]
    conn = db.connect()
    want_m, want_t, by_imdb = [], [], []
    for it in items:
        if it["tmdb"]:
            lid = it["tmdb"] + (db.TV_OFFSET if it["tv"] else 0)
            if not conn.execute("SELECT 1 FROM movies WHERE id=?", (lid,)).fetchone():
                (want_t if it["tv"] else want_m).append(it["tmdb"])
        elif it["imdb"]:
            r = conn.execute("SELECT id FROM movies WHERE imdb_id=? ORDER BY id LIMIT 1", (it["imdb"],)).fetchone()
            if r:
                it["lid"] = r["id"]
            else:
                by_imdb.append(it)
    if by_imdb and tmdb_import.configured():
        found = await asyncio.gather(*(tmdb_import.find_by_external(t, "imdb", it["imdb"]) for it in by_imdb))
        for it, (tid, media) in zip(by_imdb, found):
            if tid:
                it["tmdb"], it["tv"] = tid, media == "tv"
                (want_t if it["tv"] else want_m).append(tid)
    if want_m or want_t:
        await tmdb_import.import_titles(list(dict.fromkeys(want_m)), list(dict.fromkeys(want_t)))
    out, seen = [], set()
    for it in items:
        lid = it.get("lid") or (it["tmdb"] + (db.TV_OFFSET if it["tv"] else 0) if it["tmdb"] else None)
        if lid and lid not in seen and conn.execute("SELECT 1 FROM movies WHERE id=?", (lid,)).fetchone():
            seen.add(lid)
            out.append(lid)
    return out


async def build_one(it):
    kind, val = parse_source(it["url"])
    if kind != "imdb" and not tmdb_import.configured():
        raise RuntimeError("TMDB_TOKEN saknas")
    t = tmdb_import.Tmdb()
    try:
        lids = await (_from_imdb(t, val) if kind == "imdb" else _from_mdblist(t, val) if kind == "mdblist"
                      else _from_tmdb(t, kind, val))
    finally:
        await t.close()
    if not lids:
        raise RuntimeError("Inga titlar hittades")
    conn = db.connect()
    pop = sum(r[0] or 0 for r in conn.execute(
        "SELECT popularity FROM movies WHERE id IN (%s)" % ",".join(map(str, lids[:20]))))
    with conn:
        conn.execute("DELETE FROM list_movies WHERE list_id=?", (it["list_id"],))
        conn.execute("INSERT OR REPLACE INTO lists(id,name,description,kind,source_id,popularity) VALUES(?,?,?,?,?,?)",
                     (it["list_id"], it["title"], it.get("note") or "", "curated", None, pop))
        conn.executemany("INSERT INTO list_movies(list_id,movie_id,rank) VALUES(?,?,?)",
                         [(it["list_id"], m, i) for i, m in enumerate(lids, start=1)])
    return len(lids)


async def build(keys=None):
    async with _lock:
        for it in config()["items"]:
            if (keys is not None and it["key"] not in keys) or it.get("builtin"):
                continue
            _set_state(it["key"], building=True, tried=int(time.time()))
            try:
                n = await build_one(it)
                _set_state(it["key"], at=int(time.time()), count=n, error=None, building=False)
                log.info("Collection %s: %d titlar", it["title"], n)
            except (Exception, SystemExit) as ex:  # noqa: BLE001  (Tmdb kastar SystemExit vid 401)
                _set_state(it["key"], error=str(ex)[:200], building=False)
                log.warning("Collection %s kunde inte byggas: %s", it["title"], ex)


def _due(it, s):
    """Byggs om en gång per dygn. Efter ett fel: nästa timme, men mdblist (högst 1000 API-anrop per dygn)
    tidigast efter sex timmar."""
    now = time.time()
    if now - int(s.get("at") or 0) <= 86400 and not s.get("error"):
        return False
    if s.get("error") and "mdblist.com/" in (it.get("url") or "") and now - int(s.get("tried") or 0) < 6 * 3600:
        return False
    return True


def build_bg(keys=None):
    from . import bg
    bg.spawn(build(keys))


async def loop():
    await asyncio.sleep(120)
    # rensa kvarblivna "bygger"-flaggor från en omstart
    for k in list(_state()):
        _set_state(k, building=False)
    while True:
        r = config().get("random") or {}
        n_slots = sum(1 for i in config()["items"] if i.get("random"))
        want = int(r.get("count") or 0) if r.get("enabled") else 0
        if n_slots != want or (want and time.time() - int(db.get_meta("collections_random_at") or 0) > 86400):
            try:
                await rotate()
            except Exception as ex:  # noqa: BLE001
                log.warning("Slumpade samlingar: %s", ex)
        st = _state()
        stale = [i["key"] for i in config()["items"] if not i.get("builtin") and _due(i, st.get(i["key"]) or {})]
        if stale:
            await build(stale)
        await asyncio.sleep(3600)
