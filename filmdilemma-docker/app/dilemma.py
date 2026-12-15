"""Vad ska jag se? (originalets "Dilemma solver"): föreslår filmer utifrån känsla, era, språk m.m.

Cookien fd_dilemma_scope väljer var den letar:
  plex – bara titlar i ditt Plex-bibliotek (lokal databas)
  tmdb – TMDB och IMDb: TMDB:s API (discover) blandat med högt betygsatta titlar ur IMDb:s datafiler
         (översatta till TMDB-id), titlar i Plex utesluts
  all  – båda: förslag från Plex och från TMDB/IMDb blandas
"""
import random

import json
import logging

from . import db, imdb, tmdb_import, tvdb

log = logging.getLogger("dilemma")
from .serializers import UserState, movie_card

# Känsla -> (genrer där minst en ska finnas, genrer som inte får finnas, nyckelord som ger extra poäng)
# (TMDB:s seriegenrer heter delvis annorlunda: "Action & Adventure", "Sci-Fi & Fantasy", "War & Politics", "Kids")
FEELINGS = {
    "light-funny": ({"Comedy"}, {"Horror", "War", "War & Politics"}, set()),
    "tense": ({"Thriller", "Action", "Crime", "Action & Adventure", "Mystery"}, {"Comedy", "Family", "Animation", "Kids"}, set()),
    "dark": ({"Crime", "Thriller", "War", "Drama", "War & Politics"}, {"Comedy", "Family", "Animation", "Romance", "Kids"},
             {"neo-noir", "violence", "revenge", "serial killer", "gangster", "dystopia", "corruption"}),
    "moving": ({"Drama", "Romance"}, {"Horror", "Comedy", "Action"},
               {"grief", "loss of loved one", "terminal illness", "tragedy", "friendship", "coming of age"}),
    "mind-bending": ({"Science Fiction", "Mystery", "Thriller", "Sci-Fi & Fantasy"}, {"Family", "Comedy", "Kids"},
                     {"time travel", "twist ending", "dream", "parallel world", "alternate reality",
                      "memory", "artificial intelligence (a.i.)", "simulated reality", "time loop", "nonlinear timeline"}),
    "scary": ({"Horror"}, {"Comedy", "Family", "Animation", "Kids"}, set()),
    "comforting": ({"Family", "Animation", "Comedy", "Romance", "Kids"},
                   {"Horror", "Thriller", "War", "Crime", "Action", "War & Politics"}, set()),
}
NEVER = ("News", "Talk", "Reality", "Soap")

# Samma känslor för TV-serier (TMDB:s seriegenrer)
FEELINGS_TV = {
    "light-funny": ({"Comedy"}, {"Crime", "War & Politics", "Documentary"}, set()),
    "tense": ({"Action & Adventure", "Crime", "Mystery"}, {"Comedy", "Kids", "Family"}, set()),
    "dark": ({"Crime", "Drama", "War & Politics"}, {"Comedy", "Kids", "Family", "Animation"},
             {"neo-noir", "violence", "revenge", "serial killer", "gangster", "dystopia", "corruption"}),
    "moving": ({"Drama"}, {"Comedy", "Crime", "Action & Adventure"},
               {"grief", "loss of loved one", "terminal illness", "tragedy", "friendship", "coming of age"}),
    "mind-bending": ({"Sci-Fi & Fantasy", "Mystery"}, {"Kids", "Comedy"},
                     {"time travel", "twist ending", "parallel world", "alternate reality", "time loop", "dystopia"}),
    "scary": ({"Mystery", "Sci-Fi & Fantasy", "Drama"}, {"Comedy", "Kids", "Family"},
              {"horror", "supernatural", "ghost", "zombie", "vampire", "demon", "monster", "haunted house"}),
    "comforting": ({"Family", "Animation", "Comedy", "Kids"}, {"Crime", "War & Politics", "Action & Adventure"}, set()),
}
TMDB_TV_GENRES = {"Action & Adventure": 10759, "Animation": 16, "Comedy": 35, "Crime": 80, "Documentary": 99,
                  "Drama": 18, "Family": 10751, "Kids": 10762, "Mystery": 9648, "News": 10763, "Reality": 10764,
                  "Sci-Fi & Fantasy": 10765, "Soap": 10766, "Talk": 10767, "War & Politics": 10768, "Western": 37}


# Samma känslor med IMDb:s genrer: (minst en av, inga av)
IMDB_FEELINGS = {
    "light-funny": ({"Comedy"}, {"Horror", "War"}),
    "tense": ({"Thriller", "Action", "Crime", "Mystery"}, {"Comedy", "Family", "Animation"}),
    "dark": ({"Crime", "Thriller", "War", "Film-Noir"}, {"Comedy", "Family", "Animation", "Romance"}),
    "moving": ({"Drama", "Romance"}, {"Horror", "Comedy", "Action"}),
    "mind-bending": ({"Sci-Fi", "Mystery"}, {"Family", "Comedy"}),
    "scary": ({"Horror"}, {"Comedy", "Family", "Animation"}),
    "comforting": ({"Family", "Animation", "Comedy", "Romance"}, {"Horror", "Thriller", "War", "Crime"}),
}
IMDB_NEVER = ("Reality-TV", "Talk-Show", "Game-Show", "News", "Adult", "Short")


def scope_from_request(request):
    v = (request.cookies.get("fd_dilemma_scope") or "").lower()
    if v in ("plex", "tmdb", "all"):
        return v
    # Standard: Plex om biblioteket är synkat, annars hela katalogen
    has_plex = db.connect().execute("SELECT 1 FROM plex_library LIMIT 1").fetchone()
    return "plex" if has_plex else "all"


def finalists(params, user_id, scope, media="movie"):
    """Förslag ur den lokala databasen (används för Plex-läget och för egna listor).
    media = "movie" (Filmförslag) eller "tv" (TV-förslag)."""
    conn = db.connect()
    where, args = [], []
    plex_only = scope == "plex"
    feelings = FEELINGS_TV if media == "tv" else FEELINGS
    where.append("NOT EXISTS (SELECT 1 FROM json_each(m.genres) j WHERE j.value IN ('News','Talk','Reality','Soap'))")
    where.append("m.media_type = 'tv'" if media == "tv" else "COALESCE(m.media_type,'movie') = 'movie'")
    if plex_only:
        where.append("m.id IN (SELECT tmdb_id FROM plex_library)")
    elif media == "tv":
        where.append("(m.vote_count >= 50 OR m.id IN (SELECT tmdb_id FROM plex_library))")
    else:
        where.append("""((m.vote_count >= 150 AND COALESCE(m.runtime, 90) >= 60)
                        OR m.id IN (SELECT tmdb_id FROM plex_library))""")

    source = params.get("source")
    if source == "watchlist" and user_id:
        where.append("m.id IN (SELECT movie_id FROM watchlist WHERE user_id=%d)" % user_id)
    elif source == "rewatch" and user_id:
        where.append("m.id IN (SELECT movie_id FROM ratings WHERE user_id=%d AND rating >= 8)" % user_id)

    anchor = params.get("anchor")
    anchor_ids = None
    if anchor and str(anchor).isdigit():
        from .main import similar_rows  # undvik cirkulär import vid start
        anchor_ids = [r["id"] for r in similar_rows(int(anchor), 200)]
        if not anchor_ids:
            return {"finalists": [], "total": 0}
        where.append("m.id IN (%s)" % ",".join(map(str, anchor_ids)))

    feeling = params.get("feeling") or "surprise"
    boost_kw = set()
    if feeling in feelings and not source and not anchor_ids:
        want, avoid, boost_kw = feelings[feeling]
        where.append("EXISTS (SELECT 1 FROM json_each(m.genres) j WHERE j.value IN (%s))" % ",".join("?" * len(want)))
        args += sorted(want)
        where.append("NOT EXISTS (SELECT 1 FROM json_each(m.genres) j WHERE j.value IN (%s))"
                     % ",".join("?" * len(avoid)))
        args += sorted(avoid)

    if params.get("year_min") and params.get("year_max"):
        where.append("m.year BETWEEN ? AND ?")
        args += [int(params["year_min"]), int(params["year_max"])]
    if str(params.get("not_english", "")).lower() in ("1", "true"):
        where.append("m.original_language != 'en'")
    max_rt = params.get("max_runtime")
    if max_rt and str(max_rt).isdigit() and media != "tv":
        where.append("COALESCE(m.runtime, 0) <= ?")
        args.append(int(max_rt))
    w = (params.get("with") or "").lower()
    if w in ("kids", "family", "children"):
        where.append("EXISTS (SELECT 1 FROM json_each(m.genres) j WHERE j.value IN ('Family','Animation'))")

    providers = []   # tjänstväljaren är borttagen; filtrera aldrig på streamingtjänst
    if providers and not plex_only:
        region = (params.get("region") or "SE").upper().replace("'", "")
        where.append("""EXISTS (SELECT 1 FROM json_each(json_extract(m.providers, '$.%s.flatrate')) p
            WHERE p.value IN (%s))""" % (region, ",".join(providers)))

    exclude = [x for x in str(params.get("exclude") or "").split(",") if x.strip().isdigit()]
    if exclude:
        where.append("m.id NOT IN (%s)" % ",".join(exclude))

    base_where = " AND ".join(where)
    # Hoppa över filmer användaren redan sett (Plex-historik/markeringar) när det finns annat att välja
    unseen_where = base_where
    if user_id and source != "rewatch":
        unseen_where += " AND m.id NOT IN (SELECT movie_id FROM watched WHERE user_id=%d)" % user_id

    n = max(1, min(10, int(params.get("n") or 3)))
    for wsql in (unseen_where, base_where):
        total = conn.execute(f"SELECT COUNT(*) FROM movies m WHERE {wsql}", args).fetchone()[0]
        if total:
            break
    if not total:
        return {"finalists": [], "total": 0}

    # Slumpa bland de bättre filmerna: viktat på betyg och (för känslan) matchande nyckelord
    kw_sql, kw_args = "0", []
    if boost_kw:
        kw_sql = """(SELECT COUNT(*) FROM movie_keywords mk JOIN keywords k ON k.id=mk.keyword_id
                     WHERE mk.movie_id=m.id AND k.name IN (%s))""" % ",".join("?" * len(boost_kw))
        kw_args = sorted(boost_kw)
    rows = conn.execute(f"""SELECT m.* FROM movies m WHERE {wsql}
        ORDER BY (COALESCE(m.vote_average, 6) + {kw_sql} * 1.5) * (0.55 + (ABS(RANDOM()) % 1000) / 1000.0) DESC
        LIMIT ?""", args + kw_args + [n]).fetchall()
    st = UserState(user_id)
    out = []
    for r in rows:
        card = movie_card(r, st)
        card["providers"] = []
        out.append(card)
    return {"finalists": out, "total": total, "scope": scope}


# ---------------------------------------------------------------- direkt mot TMDB

TMDB_GENRES = {"Action": 28, "Adventure": 12, "Animation": 16, "Comedy": 35, "Crime": 80, "Documentary": 99,
               "Drama": 18, "Family": 10751, "Fantasy": 14, "History": 36, "Horror": 27, "Music": 10402,
               "Mystery": 9648, "Romance": 10749, "Science Fiction": 878, "TV Movie": 10770, "Thriller": 53,
               "War": 10752, "Western": 37}


def _ids(names):
    return sorted({TMDB_GENRES[n] for n in names if n in TMDB_GENRES})


async def tmdb_candidates(params, user_id, n, media="movie"):
    """Frågar TMDB direkt (discover/recommendations) och returnerar lokala id:n (importerar vid behov)."""
    if not tmdb_import.configured():
        return [], 0
    if media == "tv":
        return await tmdb_tv_candidates(params, user_id, n)
    conn = db.connect()
    skip = {r[0] for r in conn.execute("SELECT tmdb_id FROM plex_library")}
    if user_id:
        skip |= {r[0] for r in conn.execute("SELECT movie_id FROM watched WHERE user_id=?", (user_id,))}
    skip |= {int(x) for x in str(params.get("exclude") or "").split(",") if x.strip().isdigit()}
    not_en = str(params.get("not_english", "")).lower() in ("1", "true")
    max_rt = params.get("max_runtime")

    t = tmdb_import.Tmdb()
    try:
        anchor = params.get("anchor")
        if anchor and str(anchor).isdigit() and int(anchor) < db.TV_OFFSET:
            d = await t.get(f"/movie/{int(anchor)}/recommendations", language=tmdb_import.LANGUAGE,
                            page=random.randint(1, 2))
            results, total = (d or {}).get("results", []), (d or {}).get("total_results", 0)
        else:
            sort = random.choice(["popularity.desc", "vote_average.desc", "vote_count.desc"])
            q = {"language": tmdb_import.LANGUAGE, "include_adult": "false", "include_video": "false",
                 "vote_count.gte": 500 if sort == "vote_average.desc" else 100, "sort_by": sort,
                 "with_runtime.gte": 60}
            feeling = params.get("feeling") or "surprise"
            if feeling in FEELINGS:
                want, avoid, _ = FEELINGS[feeling]
                q["with_genres"] = "|".join(map(str, _ids(want)))
                q["without_genres"] = ",".join(map(str, _ids(avoid)))
            if params.get("year_min") and params.get("year_max"):
                q["primary_release_date.gte"] = f"{int(params['year_min'])}-01-01"
                q["primary_release_date.lte"] = f"{int(params['year_max'])}-12-31"
            if max_rt and str(max_rt).isdigit():
                q["with_runtime.lte"] = int(max_rt)
            if str(params.get("with") or "").lower() in ("kids", "family", "children"):
                q["with_genres"] = "10751|16"
            if not_en:
                q["vote_count.gte"] = 40
            first = await t.get("/discover/movie", page=1, **q)
            total = (first or {}).get("total_results", 0)
            pages = min(20, (first or {}).get("total_pages", 1))
            page = random.randint(1, max(1, pages))
            d = first if page == 1 else await t.get("/discover/movie", page=page, **q)
            results = (d or {}).get("results", [])
        results = [m for m in results if m["id"] not in skip and not m.get("adult")
                   and not (not_en and m.get("original_language") == "en")]
        random.shuffle(results)
        picked = results[:n]
        have = {r[0] for r in conn.execute("SELECT id FROM movies WHERE id IN (%s)"
                                           % ",".join(str(m["id"]) for m in picked))} if picked else set()
        for m in picked:
            if m["id"] not in have:
                full = await tmdb_import.fetch_movie(t, m["id"])
                if full:
                    tmdb_import.save_movie(conn, full)
        conn.commit()
    finally:
        await t.close()
    return [m["id"] for m in picked], total


async def tmdb_tv_candidates(params, user_id, n):
    """TV-serier direkt från TMDB. Returnerar lokala id:n (TV_OFFSET + serie-id)."""
    conn = db.connect()
    off = db.TV_OFFSET
    skip = {r[0] for r in conn.execute("SELECT tmdb_id FROM plex_library")}
    if user_id:
        skip |= {r[0] for r in conn.execute("SELECT movie_id FROM watched WHERE user_id=?", (user_id,))}
    skip |= {int(x) for x in str(params.get("exclude") or "").split(",") if x.strip().isdigit()}
    not_en = str(params.get("not_english", "")).lower() in ("1", "true")
    t = tmdb_import.Tmdb()
    try:
        anchor = params.get("anchor")
        if anchor and str(anchor).isdigit() and int(anchor) > off:
            d = await t.get(f"/tv/{int(anchor) - off}/recommendations", language=tmdb_import.LANGUAGE,
                            page=random.randint(1, 2))
            results, total = (d or {}).get("results", []), (d or {}).get("total_results", 0)
        else:
            sort = random.choice(["popularity.desc", "vote_average.desc", "vote_count.desc"])
            q = {"language": tmdb_import.LANGUAGE, "include_adult": "false",
                 "vote_count.gte": 300 if sort == "vote_average.desc" else 80, "sort_by": sort}
            feeling = params.get("feeling") or "surprise"
            avoid_ids = {10763, 10764, 10766, 10767}
            if feeling in FEELINGS_TV:
                want, avoid, _ = FEELINGS_TV[feeling]
                q["with_genres"] = "|".join(str(TMDB_TV_GENRES[g]) for g in sorted(want) if g in TMDB_TV_GENRES)
                avoid_ids |= {TMDB_TV_GENRES[g] for g in avoid if g in TMDB_TV_GENRES}
            q["without_genres"] = ",".join(map(str, sorted(avoid_ids)))
            if params.get("year_min") and params.get("year_max"):
                q["first_air_date.gte"] = f"{int(params['year_min'])}-01-01"
                q["first_air_date.lte"] = f"{int(params['year_max'])}-12-31"
            if str(params.get("with") or "").lower() in ("kids", "family", "children"):
                q["with_genres"] = "10751|10762|16"
            first = await t.get("/discover/tv", page=1, **q)
            total = (first or {}).get("total_results", 0)
            pages = min(20, (first or {}).get("total_pages", 1))
            page = random.randint(1, max(1, pages))
            d = first if page == 1 else await t.get("/discover/tv", page=page, **q)
            results = (d or {}).get("results", [])
        results = [m for m in results if off + m["id"] not in skip
                   and not (not_en and m.get("original_language") == "en")]
        random.shuffle(results)
        picked = [m["id"] for m in results[:n]]
        if picked:
            await tmdb_import.import_tv_ids(t, picked, conn)
    finally:
        await t.close()
    return [off + i for i in picked], total


async def imdb_candidates(params, user_id, n, media="movie"):
    """Högt betygsatta titlar ur IMDb:s datafiler, översatta till TMDB (och importerade vid behov).

    Titlar som bara finns på IMDb (inget TMDB-id) hoppas över: sidan bygger på TMDB:s data."""
    if not tmdb_import.configured() or params.get("anchor") or not imdb.count():
        return []
    conn = db.connect()
    kind = "tv" if media == "tv" else "movie"
    where, args = ["kind=?", "rating>=?", "votes>=?"], [kind, 6.5, 5000 if kind == "movie" else 2000]
    feeling = params.get("feeling") or "surprise"
    want, avoid = IMDB_FEELINGS.get(feeling, (set(), set()))
    if str(params.get("with") or "").lower() in ("kids", "family", "children"):
        want, avoid = {"Family", "Animation"}, {"Horror"}
    if want:
        where.append("(" + " OR ".join("genres LIKE ?" for _ in want) + ")")
        args += [f"%,{g},%" for g in sorted(want)]
    for g in sorted(set(avoid) | set(IMDB_NEVER)):
        where.append("genres NOT LIKE ?")
        args.append(f"%,{g},%")
    if params.get("year_min") and params.get("year_max"):
        where.append("year BETWEEN ? AND ?")
        args += [int(params["year_min"]), int(params["year_max"])]
    max_rt = params.get("max_runtime")
    if kind == "movie":
        where.append("(runtime IS NULL OR runtime >= 60)")
        if max_rt and str(max_rt).isdigit():
            where.append("(runtime IS NULL OR runtime <= ?)")
            args.append(int(max_rt))
    # Sådant som redan finns i Plex eller är sett (kända IMDb-id)
    where.append("""tconst NOT IN (SELECT m.imdb_id FROM movies m WHERE m.imdb_id IS NOT NULL AND
                    (m.id IN (SELECT tmdb_id FROM plex_library) OR m.id IN (SELECT movie_id FROM watched WHERE user_id=?)))""")
    args.append(user_id or 0)
    rows = conn.execute(f"SELECT tconst FROM imdb_titles WHERE {' AND '.join(where)} ORDER BY random() LIMIT ?",
                        args + [n * 3]).fetchall()
    if not rows:
        return []
    skip = {r[0] for r in conn.execute("SELECT tmdb_id FROM plex_library")}
    if user_id:
        skip |= {r[0] for r in conn.execute("SELECT movie_id FROM watched WHERE user_id=?", (user_id,))}
    skip |= {int(x) for x in str(params.get("exclude") or "").split(",") if x.strip().isdigit()}
    not_en = str(params.get("not_english", "")).lower() in ("1", "true")
    out = []
    t = tmdb_import.Tmdb()
    try:
        for r in rows:
            if len(out) >= n:
                break
            tid, m = await tmdb_import.find_by_external(t, "imdb", r[0])
            if not tid or m != kind:
                continue
            mid = tid + db.TV_OFFSET if kind == "tv" else tid
            if mid in skip:
                continue
            if not conn.execute("SELECT 1 FROM movies WHERE id=?", (mid,)).fetchone():
                if kind == "tv":
                    await tmdb_import.import_tv_ids(t, [tid], conn)
                else:
                    full = await tmdb_import.fetch_movie(t, tid)
                    if not full or full.get("adult"):
                        continue
                    tmdb_import.save_movie(conn, full)
                conn.commit()
            row = conn.execute("SELECT original_language FROM movies WHERE id=?", (mid,)).fetchone()
            if not row or (not_en and row[0] == "en"):
                continue
            out.append(mid)
    finally:
        await t.close()
    return out


async def tvdb_candidates(params, user_id, n):
    """Serier från TheTVDB (filter på land, språk, genre och poäng), översatta till TMDB och importerade."""
    if not tvdb.configured() or not tmdb_import.configured() or params.get("anchor"):
        return []
    ids = await tvdb.series_candidates(params, n)
    if not ids:
        return []
    conn = db.connect()
    skip = {r[0] for r in conn.execute("SELECT tmdb_id FROM plex_library")}
    if user_id:
        skip |= {r[0] for r in conn.execute("SELECT movie_id FROM watched WHERE user_id=?", (user_id,))}
    skip |= {int(x) for x in str(params.get("exclude") or "").split(",") if x.strip().isdigit()}
    feeling = params.get("feeling") or "surprise"
    avoid = set(FEELINGS_TV[feeling][1]) if feeling in FEELINGS_TV else set()
    avoid |= set(NEVER)
    out = []
    t = tmdb_import.Tmdb()
    try:
        for tv_id in ids[:n * 3]:
            if len(out) >= n:
                break
            tid, m = await tmdb_import.find_by_external(t, "tvdb", tv_id)
            if not tid or m != "tv":
                continue
            mid = db.TV_OFFSET + tid
            if mid in skip:
                continue
            if not conn.execute("SELECT 1 FROM movies WHERE id=?", (mid,)).fetchone():
                await tmdb_import.import_tv_ids(t, [tid], conn)
                conn.commit()
            row = conn.execute("SELECT genres FROM movies WHERE id=?", (mid,)).fetchone()
            if not row:
                continue
            try:
                gs = set(json.loads(row["genres"] or "[]"))
            except ValueError:
                gs = set()
            if gs & avoid:
                continue
            conn.execute("UPDATE movies SET tvdb_id=? WHERE id=? AND tvdb_id IS NULL", (tv_id, mid))
            out.append(mid)
        conn.commit()
    finally:
        await t.close()
    return out


async def catalog_candidates(params, user_id, n, media="movie"):
    """TMDB, IMDb och (för serier) TheTVDB tillsammans: slumpvis blandade, utan dubbletter."""
    ids, total = await tmdb_candidates(params, user_id, n, media)
    lists = [list(ids)]
    sources = [imdb_candidates(params, user_id, n, media)]
    if media == "tv":
        sources.append(tvdb_candidates(params, user_id, n))
    for src in sources:
        try:
            extra = await src
        except Exception as ex:  # noqa: BLE001 – tilläggskällor: TMDB räcker om något går fel
            log.info("Förslagskälla misslyckades: %s", ex)
            extra = []
        lists.append(extra)
        total += len(extra)
    out = []
    lists = [x for x in lists if x]
    while lists and len(out) < n:
        lst = random.choice(lists)
        i = lst.pop(0)
        if i not in out:
            out.append(i)
        lists = [x for x in lists if x]
    return out, total


async def finalists_any(params, user_id, scope, media="movie"):
    """Väljer källa: plex (lokalt), tmdb (direkt mot TMDB) eller all (blandat). media = movie/tv."""
    n = max(1, min(10, int(params.get("n") or 3)))
    if params.get("source") or scope == "plex":
        return finalists(params, user_id, "plex" if scope == "plex" else "all", media)
    ids, total = await catalog_candidates(params, user_id, n, media)
    if scope == "all":
        local = finalists(params, user_id, "plex", media)
        mix = local["finalists"] + []
        conn = db.connect()
        st = UserState(user_id)
        rows = {r["id"]: r for r in conn.execute("SELECT * FROM movies WHERE id IN (%s)"
                                                 % ",".join(map(str, ids)))} if ids else {}
        tm = [dict(movie_card(rows[i], st), providers=[]) for i in ids if i in rows]
        out = []
        while (mix or tm) and len(out) < n:
            if mix and (not tm or random.random() < 0.5):
                out.append(mix.pop(0))
            else:
                out.append(tm.pop(0))
        return {"finalists": out, "total": local["total"] + total, "scope": scope}
    conn = db.connect()
    st = UserState(user_id)
    rows = {r["id"]: r for r in conn.execute("SELECT * FROM movies WHERE id IN (%s)"
                                             % ",".join(map(str, ids)))} if ids else {}
    return {"finalists": [dict(movie_card(rows[i], st), providers=[]) for i in ids if i in rows],
            "total": total, "scope": scope}


def media_from_request(request, tv_page=False):
    """Filmer, TV-serier eller båda – väljs i rutan (cookien fd_dilemma_media)."""
    if tv_page:
        return "tv"
    v = (request.cookies.get("fd_dilemma_media") or "").lower()
    return v if v in ("movie", "tv", "both") else "movie"


async def finalists_media(params, user_id, scope, media):
    """Som finalists_any men med media = movie, tv eller both (blandar filmer och serier)."""
    anchor = params.get("anchor")
    if anchor and str(anchor).isdigit():
        # "Mer som den här": följ ankarets typ
        media = "tv" if int(anchor) > db.TV_OFFSET else "movie"
    if media != "both":
        return await finalists_any(params, user_id, scope, media)
    n = max(1, min(10, int(params.get("n") or 3)))
    mov = await finalists_any(params, user_id, scope, "movie")
    tv = await finalists_any(params, user_id, scope, "tv")
    a, b = list(mov["finalists"]), list(tv["finalists"])
    out = []
    while (a or b) and len(out) < n:
        if a and (not b or random.random() < 0.5):
            out.append(a.pop(0))
        else:
            out.append(b.pop(0))
    return {"finalists": out, "total": (mov.get("total") or 0) + (tv.get("total") or 0), "scope": scope}
