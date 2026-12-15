"""TheTVDB (API v4): serieförslag till "Vad ska jag se?".

Kräver TVDB_API_KEY och, för nycklar som hör till en prenumeration, TVDB_PIN.
Inloggningstoken gäller en månad och sparas i databasen (meta). Seriernas TheTVDB-id översätts till
TMDB via TMDB:s /find, så att sidan kan visa dem med TMDB:s data.
"""
import json
import logging
import random
import time

import httpx

from . import config, db

log = logging.getLogger("tvdb")

API = (config.env("TVDB_URL", "https://api4.thetvdb.com/v4") or "https://api4.thetvdb.com/v4").rstrip("/")
API_KEY = config.env("TVDB_API_KEY")
PIN = config.env("TVDB_PIN")
TIMEOUT = httpx.Timeout(15, connect=6)
NAME = "TheTVDB"


class TvdbError(Exception):
    pass


def configured():
    return bool(API_KEY)


async def _login(c):
    body = {"apikey": API_KEY}
    if PIN:
        body["pin"] = PIN
    r = await c.post(f"{API}/login", json=body)
    if r.status_code == 401:
        raise TvdbError("TheTVDB godkänner inte API-nyckeln" + (" eller PIN-koden." if PIN else
                        ". Hör nyckeln till en prenumeration behövs också TVDB_PIN."))
    if r.status_code != 200:
        raise TvdbError(f"TheTVDB svarade {r.status_code} vid inloggning.")
    tok = ((r.json() or {}).get("data") or {}).get("token")
    if not tok:
        raise TvdbError("TheTVDB skickade ingen token.")
    db.set_meta("tvdb_token", json.dumps({"token": tok, "exp": int(time.time()) + 25 * 86400, "key": API_KEY[-6:]}))
    return tok


async def _token(c, fresh=False):
    if not fresh:
        try:
            d = json.loads(db.get_meta("tvdb_token") or "{}")
            if d.get("token") and d.get("exp", 0) > time.time() and d.get("key") == API_KEY[-6:]:
                return d["token"]
        except ValueError:
            pass
    return await _login(c)


async def get(c, path, **params):
    """GET mot API:t. Loggar in igen en gång om token har gått ut."""
    for attempt in (0, 1):
        tok = await _token(c, fresh=bool(attempt))
        r = await c.get(f"{API}{path}", params=params, headers={"Authorization": f"Bearer {tok}"})
        if r.status_code == 401 and not attempt:
            continue
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise TvdbError(f"TheTVDB svarade {r.status_code} på {path}.")
        return (r.json() or {}).get("data")
    return None


def client():
    return httpx.AsyncClient(timeout=TIMEOUT, headers={"Accept": "application/json"})


async def genres(c):
    """{namn: id} från /genres (sparas en vecka)."""
    try:
        d = json.loads(db.get_meta("tvdb_genres") or "{}")
        if d.get("at", 0) > time.time() - 7 * 86400 and d.get("map"):
            return d["map"]
    except ValueError:
        pass
    data = await get(c, "/genres") or []
    m = {g["name"]: g["id"] for g in data if g.get("name") and g.get("id")}
    db.set_meta("tvdb_genres", json.dumps({"at": int(time.time()), "map": m}))
    return m


# Känsla -> TheTVDB-genrer (minst en av) och genrer som inte får finnas
FEELINGS = {
    "light-funny": (["Comedy"], {"Horror", "War"}),
    "tense": (["Thriller", "Action", "Crime", "Mystery"], {"Comedy", "Children", "Family"}),
    "dark": (["Crime", "Thriller", "War", "Drama"], {"Comedy", "Children", "Family", "Animation"}),
    "moving": (["Drama", "Romance"], {"Comedy", "Horror"}),
    "mind-bending": (["Science Fiction", "Mystery", "Fantasy"], {"Children", "Comedy"}),
    "scary": (["Horror", "Thriller"], {"Comedy", "Children", "Family"}),
    "comforting": (["Family", "Animation", "Comedy", "Children"], {"Horror", "Crime", "War"}),
}
# Ursprungsland och originalspråk (TheTVDB kräver båda i /series/filter)
ORIGINS = [("usa", "eng", 6), ("gbr", "eng", 3), ("swe", "swe", 1), ("dnk", "dan", 1), ("nor", "nor", 1),
           ("kor", "kor", 1), ("esp", "spa", 1), ("fra", "fra", 1), ("deu", "deu", 1), ("jpn", "jpn", 1)]
SKIP_GENRES = {"Reality", "Talk Show", "Game Show", "News", "Soap", "Home and Garden", "Podcast", "Indie"}


async def series_candidates(params, n):
    """Slumpar serier ur TheTVDB:s filter (sorterat på poäng). Returnerar en lista med TheTVDB-id."""
    not_en = str(params.get("not_english", "")).lower() in ("1", "true")
    feeling = params.get("feeling") or "surprise"
    want, avoid = FEELINGS.get(feeling, ([], set()))
    if str(params.get("with") or "").lower() in ("kids", "family", "children"):
        want, avoid = ["Children", "Family", "Animation"], {"Horror"}
    pool = [o for o in ORIGINS if not (not_en and o[1] == "eng")]
    async with client() as c:
        gmap = await genres(c)
        out = []
        for _ in range(2):            # två slumpade kombinationer (land/språk/genre)
            country, lang, _w = random.choices(pool, weights=[o[2] for o in pool])[0]
            q = {"country": country, "lang": lang, "sort": "score", "sortType": "desc"}
            g = random.choice(want) if want else None
            if g and g in gmap:
                q["genre"] = gmap[g]
            if params.get("year_min") and params.get("year_max"):
                lo, hi = int(params["year_min"]), int(params["year_max"])
                if hi - lo <= 15:
                    q["year"] = random.randint(lo, hi)
            rows = await get(c, "/series/filter", **q) or []
            top = []
            for s in rows[:80]:
                gs = {x.get("name") if isinstance(x, dict) else x for x in (s.get("genres") or [])}
                if gs & (avoid | SKIP_GENRES):
                    continue
                yr = s.get("year") or (s.get("firstAired") or "")[:4]
                if params.get("year_min") and params.get("year_max") and str(yr).isdigit() and \
                        not int(params["year_min"]) <= int(yr) <= int(params["year_max"]):
                    continue
                top.append(s["id"])
            random.shuffle(top)
            out += top[:n * 2]
        return list(dict.fromkeys(out))


async def test():
    """Anslutningstest: logga in och hämta genrer."""
    async with client() as c:
        t0 = time.monotonic()
        await _token(c, fresh=True)
        g = await genres(c)
        s = await get(c, "/series/81189")   # Breaking Bad
        return round((time.monotonic() - t0) * 1000), len(g), (s or {}).get("name")
