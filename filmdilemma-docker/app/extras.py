"""Filmsidans extrafunktioner: stillbilder (TMDB), remix av liknande filmer och gissningsspelen
(Cast Guess, Plot Guess, Stills Guess, Genre Guess)."""
import base64
import hashlib
import hmac
import json
import logging
import os
import random
import re
import time

from . import db, tmdb_import

log = logging.getLogger("extras")

IMG = "https://image.tmdb.org/t/p/"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS movie_stills (
    movie_id INTEGER PRIMARY KEY,
    data TEXT NOT NULL,
    fetched_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS game_scores (
    user_id INTEGER NOT NULL,
    game TEXT NOT NULL,
    points INTEGER NOT NULL,
    correct INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS game_scores_g ON game_scores(game, created_at);
"""
_ready = False


def ensure():
    global _ready
    if _ready:
        return
    conn = db.connect()
    conn.executescript(_SCHEMA)
    conn.commit()
    _ready = True


# ------------------------------------------------------------------ stillbilder

def cached_stills(mid):
    ensure()
    r = db.connect().execute("SELECT data, fetched_at FROM movie_stills WHERE movie_id=?", (mid,)).fetchone()
    if r and time.time() - r["fetched_at"] < 60 * 86400:
        return json.loads(r["data"])
    return None


async def stills(mid, limit=20):
    """Bakgrundsbilder utan text från TMDB (sparas i 60 dagar). -> [{file_path, width, height}]"""
    have = cached_stills(mid)
    if have is not None:
        return have[:limit]
    if not tmdb_import.configured():
        return []
    path = f"/tv/{mid - db.TV_OFFSET}/images" if mid > db.TV_OFFSET else f"/movie/{mid}/images"
    t = tmdb_import.Tmdb()
    try:
        data = await t.get(path, include_image_language="null")
    except (Exception, SystemExit) as ex:  # noqa: BLE001
        log.info("Stills för %s gick inte att hämta: %s", mid, ex)
        return []
    finally:
        await t.close()
    out = []
    for b in (data or {}).get("backdrops") or []:
        if b.get("file_path") and not b.get("iso_639_1"):
            out.append({"file_path": b["file_path"], "width": b.get("width"), "height": b.get("height"),
                        "vote_average": b.get("vote_average")})
    out.sort(key=lambda b: -(b.get("vote_average") or 0))
    out = out[:30]
    ensure()
    conn = db.connect()
    conn.execute("INSERT OR REPLACE INTO movie_stills(movie_id, data, fetched_at) VALUES (?,?,?)",
                 (mid, json.dumps(out), int(time.time())))
    conn.commit()
    return out[:limit]


# ------------------------------------------------------------------ remix

# nyckel -> (genre, mer/mindre, etikett)
REMIX = {
    "funnier": ("Comedy", "more", "roligare"),
    "more-thriller": ("Thriller", "more", "mer spänning"),
    "scarier": ("Horror", "more", "läskigare"),
    "more-romance": ("Romance", "more", "mer romantik"),
    "more-action": ("Action", "more", "mer action"),
    "more-scifi": ("Science Fiction", "more", "mer sci-fi"),
    "more-drama": ("Drama", "more", "mer allvar"),
    "family": ("Family", "more", "mer familjevänlig"),
    "less-horror": ("Horror", "less", "mindre läskig"),
    "less-comedy": ("Comedy", "less", "allvarligare"),
    "less-action": ("Action", "less", "mindre action"),
    "less-romance": ("Romance", "less", "mindre romantik"),
    "less-drama": ("Drama", "less", "lättsammare"),
    "less-thriller": ("Thriller", "less", "lugnare"),
}
_MORE_ORDER = ["funnier", "more-thriller", "scarier", "more-action", "more-romance", "more-scifi", "more-drama", "family"]
_LESS_ORDER = ["less-horror", "less-thriller", "less-action", "less-comedy", "less-romance", "less-drama"]


def _genres(row):
    return set(db.jl(row["genres"]) or [])


def remix_options(row):
    g = _genres(row)
    less = [k for k in _LESS_ORDER if REMIX[k][0] in g][:2]
    more = [k for k in _MORE_ORDER if REMIX[k][0] not in g][:4 - len(less)]
    keys = more[:2] + less + more[2:]
    return [{"key": k, "label": REMIX[k][2], "genre": REMIX[k][0], "direction": REMIX[k][1]} for k in keys]


def remix(row, key, similar_fn, limit=24):
    """Liknande filmer, vridna mot (eller bort från) en genre."""
    if key not in REMIX:
        return []
    genre, way, _ = REMIX[key]
    cands = similar_fn(row["id"], 400)
    mt = row["media_type"] or "movie"
    out = [r for r in cands if (r["media_type"] or "movie") == mt and (genre in _genres(r)) == (way == "more")]
    if way == "more" and len(out) < 12:
        # Fyll på med populära filmer i genren som delar nyckelord med originalet
        seen = {r["id"] for r in out} | {row["id"]}
        extra = db.connect().execute("""
            SELECT m.*, COUNT(*) AS shared FROM movie_keywords mk JOIN movies m ON m.id = mk.movie_id
            WHERE mk.keyword_id IN (SELECT keyword_id FROM movie_keywords WHERE movie_id = ?)
              AND EXISTS (SELECT 1 FROM json_each(m.genres) j WHERE j.value = ?)
              AND COALESCE(m.media_type,'movie') = COALESCE(?, 'movie') AND m.vote_count >= 50
            GROUP BY m.id ORDER BY shared DESC, m.vote_count DESC LIMIT 60""",
                                     (row["id"], genre, row["media_type"])).fetchall()
        out += [r for r in extra if r["id"] not in seen]
    return out[:limit]


# ------------------------------------------------------------------ förseglade speltoken

def _secret():
    sec = db.get_meta("game_secret")
    if not sec:
        sec = os.urandom(32).hex()
        db.set_meta("game_secret", sec)
    return bytes.fromhex(sec)


def _b64(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def seal(payload):
    """Krypterar och signerar spelets tillstånd så att det kan ligga i token (överlever omstarter)."""
    raw = json.dumps(payload, separators=(",", ":")).encode()
    nonce = os.urandom(12)
    stream = b""
    i = 0
    while len(stream) < len(raw):
        stream += hmac.new(_secret(), nonce + i.to_bytes(4, "big"), hashlib.sha256).digest()
        i += 1
    enc = bytes(a ^ b for a, b in zip(raw, stream))
    mac = hmac.new(_secret(), nonce + enc, hashlib.sha256).digest()[:12]
    return _b64(nonce + enc + mac)


def unseal(token):
    try:
        raw = base64.urlsafe_b64decode(str(token) + "=" * (-len(str(token)) % 4))
    except (ValueError, TypeError):
        return None
    if len(raw) < 25:
        return None
    nonce, enc, mac = raw[:12], raw[12:-12], raw[-12:]
    if not hmac.compare_digest(mac, hmac.new(_secret(), nonce + enc, hashlib.sha256).digest()[:12]):
        return None
    stream = b""
    i = 0
    while len(stream) < len(enc):
        stream += hmac.new(_secret(), nonce + i.to_bytes(4, "big"), hashlib.sha256).digest()
        i += 1
    try:
        return json.loads(bytes(a ^ b for a, b in zip(enc, stream)))
    except ValueError:
        return None


# ------------------------------------------------------------------ spelen

GAMES = ("cast-guess", "plot-guess", "stills-guess", "genre-guess")
SECONDS = {"plot-guess": 90}
ALLOWED = {"easy": 2, "hard": 3}
SEEN_NEEDED = 12
_POOL = {"t": 0}


def _secs(game):
    return SECONDS.get(game, 60)


def _pool():
    if time.time() - _POOL["t"] < 1800 and _POOL.get("all"):
        return _POOL
    conn = db.connect()
    rows = conn.execute("""SELECT id, year, genres, LENGTH(COALESCE(overview,'')) ol, vote_count FROM movies
                           WHERE COALESCE(media_type,'movie')='movie' AND vote_count >= 800 AND poster_path IS NOT NULL
                             AND year IS NOT NULL""").fetchall()
    plex = {r[0] for r in conn.execute("SELECT DISTINCT tmdb_id FROM plex_items WHERE tmdb_id IS NOT NULL")}
    meta = {r["id"]: (r["year"], set((db.jl(r["genres"]) or [])[:3])) for r in rows}
    _POOL.update(t=time.time(), all=list(meta), meta=meta, plex=plex,
                 plot=[r["id"] for r in rows if r["ol"] >= 120])
    return _POOL


def _seen_ids(user_id):
    if not user_id:
        return set()
    return {r[0] for r in db.connect().execute("SELECT movie_id FROM watched WHERE user_id=?", (user_id,))}


def _eligible(game, scope, user_id):
    pool = _pool()
    ids = pool["plot"] if game == "plot-guess" else pool["all"]
    if scope == "seen":
        seen = _seen_ids(user_id)
        ids = [i for i in ids if i in seen]
    return ids


def _pick(game, recent, ids):
    pool = _pool()
    if game == "stills-guess":
        ensure()
        have = {r[0] for r in db.connect().execute("SELECT movie_id FROM movie_stills WHERE LENGTH(data) > 200")}
        cached = [i for i in ids if i in have]
        if len(cached) >= 30 and random.random() < 0.7:
            ids = cached
    ids = [i for i in ids if str(i) not in recent] or ids
    if not ids:
        return None
    if random.random() < 0.5 and pool["plex"]:
        inp = [i for i in random.sample(ids, min(400, len(ids))) if i in pool["plex"]]
        if inp:
            return random.choice(inp)
    return random.choice(ids)


def _row(mid):
    return db.connect().execute("SELECT * FROM movies WHERE id=?", (mid,)).fetchone()


def _choices(row, n=3):
    """Lätt nivå: rätt film + n lockfilmer från ungefär samma tid och genre."""
    pool = _pool()
    year, genres = row["year"] or 2000, _genres(row)
    sample = random.sample(pool["all"], min(len(pool["all"]), 3000))
    pick = [i for i in sample if i != row["id"] and abs(pool["meta"][i][0] - year) <= 12 and pool["meta"][i][1] & genres][:n]
    for i in sample:
        if len(pick) >= n:
            break
        if i != row["id"] and i not in pick:
            pick.append(i)
    q = ",".join("?" * len(pick))
    rows = list(db.connect().execute(f"SELECT id, title, year FROM movies WHERE id IN ({q})", pick)) if pick else []
    ch = [{"id": r["id"], "name": r["title"], "year": r["year"]} for r in rows] + \
         [{"id": row["id"], "name": row["title"], "year": row["year"]}]
    random.shuffle(ch)
    return ch


def _director(row):
    d = [x for x in (db.jl(row["directors"]) or []) if x]
    return ", ".join(d[:3]) if d else None


def _plot_text(row, mask_fn):
    text = (row["overview"] or "").strip()
    sents = re.split(r"(?<=[.!?])\s+", text)
    out = " ".join(sents[:3])
    if len(out) > 380:
        out = out[:377].rsplit(" ", 1)[0] + " …"
    return re.sub(r"___(\s+___)+", "___", mask_fn(out, row))


def _genre_scores(row, kws):
    """Genrer med styrka 0–100: första genren starkast, nyckelord som matchar genren höjer."""
    gl = db.jl(row["genres"]) or []
    kwl = " ".join(k.lower() for k in kws)
    out = []
    for i, g in enumerate(gl[:5]):
        score = max(35, 90 - i * 15)
        if g.lower().split()[0] in kwl:
            score = min(100, score + 8)
        out.append({"name": g, "genre": g, "score": score})
    return out


async def round_(game, mode, recent, mask_fn, scope=None, user_id=None):
    mode = "easy" if mode == "easy" else "hard"
    scope = "seen" if scope == "seen" else "all"
    ids = _eligible(game, scope, user_id)
    if scope == "seen" and len(ids) < SEEN_NEEDED:
        return {"needs_scope_choice": True, "eligible": len(ids), "needed": SEEN_NEEDED, "mode": mode}
    for _ in range(8):
        mid = _pick(game, recent, ids)
        if not mid:
            return None
        row = _row(mid)
        if not row:
            continue
        extra, hint = {}, {}
        if game == "cast-guess":
            cast = [c for c in (db.jl(row["cast_json"]) or []) if c.get("name")][:4]
            if len(cast) < 4:
                continue
            extra["cast"] = [{"name": c["name"], "photo_url": (IMG + "w185" + c["profile_path"]) if c.get("profile_path") else None}
                             for c in cast]
        elif game == "plot-guess":
            extra["plot"] = _plot_text(row, mask_fn)
        elif game == "stills-guess":
            st = await stills(mid, 10)
            if len(st) < 3:
                continue
            picks = st[:3]
            random.shuffle(picks)
            extra["stills"] = [IMG + "w780" + picks[0]["file_path"]]
            extra["stills_total"] = 3
            extra["_all"] = [p["file_path"] for p in picks]
        elif game == "genre-guess":
            from .search import FILTER_GROUPS  # noqa: PLC0415
            kws = [r[0] for r in db.connect().execute(
                "SELECT k.name FROM movie_keywords mk JOIN keywords k ON k.id=mk.keyword_id WHERE mk.movie_id=?", (mid,))] \
                if _has_keywords() else []
            kwset = {k.lower() for k in kws}
            themes_all = {t.lower(): t for v in FILTER_GROUPS["theme_groups"]["groups"].values() for t in v}
            extra["genres"] = _genre_scores(row, kws)
            subs = [g for g in FILTER_GROUPS["subgenres"].get("parents", {}) if g.lower() in kwset][:4]
            extra["sub_genres"] = [{"name": s, "score": max(30, 75 - i * 12)} for i, s in enumerate(subs)]
            extra["themes"] = [themes_all[k.lower()] for k in kws if k.lower() in themes_all][:6] or kws[:6]
            if not extra["genres"]:
                continue
            if mode == "easy" and row["year"]:
                hint["decade"] = (row["year"] // 10) * 10
        state = {"g": game, "m": mid, "mo": mode, "n": 0, "t": int(time.time())}
        if "_all" in extra:
            state["s"] = extra.pop("_all")
        out = {"round_token": seal(state), "mode": mode, "scope": scope, "guesses_allowed": ALLOWED[mode],
               "seconds_limit": _secs(game), "hint": hint, "choices": _choices(row) if mode == "easy" else None,
               "needs_scope_choice": False}
        out.update(extra)
        return out
    return None


_KW = {}


def _has_keywords():
    if "ok" not in _KW:
        _KW["ok"] = bool(db.connect().execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='keywords'").fetchone())
    return _KW["ok"]


def _hint(state, row, misses):
    """Ledtrådar efter missar, per spel.
    Svår: cast/genre → decennium, sedan regissör; plot → decennium + genrer, sedan regissör;
          stills → bild 2 + decennium, sedan bild 3 + regissör.
    Lätt (två försök): en miss avslöjar regissören (plot även genrer, stills tredje bilden)."""
    g, h = state["g"], {}
    if state["mo"] == "easy":
        if g == "genre-guess" and row["year"]:
            h["decade"] = (row["year"] // 10) * 10
        if misses >= 1:
            if _director(row):
                h["director"] = _director(row)
            if g == "plot-guess":
                h["genres"] = list(db.jl(row["genres"]) or [])
        n_stills = 3 if misses >= 1 else 1
    else:
        if misses >= 1 and row["year"]:
            h["decade"] = (row["year"] // 10) * 10
            if g == "plot-guess":
                h["genres"] = list(db.jl(row["genres"]) or [])
        if misses >= 2 and _director(row):
            h["director"] = _director(row)
        n_stills = 1 + min(misses, 2)
    if g == "stills-guess" and state.get("s"):
        h["stills"] = [IMG + "w780" + p for p in state["s"][:n_stills]]
    return h


def _answer(row, card_fn):
    c = card_fn(row)
    return {"id": row["id"], "name": row["title"], "year": row["year"], "poster_url": c.get("poster_url")}


def _difficulty(row):
    vc = row["vote_count"] or 0
    return 1.0 if vc >= 8000 else 1.15 if vc >= 3000 else 1.3


def _points(state, row, guess_no, seconds_left, streak):
    """50 + sekunder kvar, gånger svårighet (mindre känd film ger bonus), plus streak-bonus.
    Andra/tredje försöket ger mindre, lätt nivå ger halva poängen."""
    diff = _difficulty(row)
    base = (50 + max(0, seconds_left)) * diff + 5 * min(max(0, streak), 6)
    base *= {1: 1.0, 2: 0.6}.get(guess_no, 0.35)
    if state["mo"] == "easy":
        base /= 2
    return max(1, int(round(base))), diff


def _save(user_id, game, points, correct):
    if not user_id:
        return False
    ensure()
    conn = db.connect()
    conn.execute("INSERT INTO game_scores(user_id, game, points, correct, created_at) VALUES (?,?,?,?,?)",
                 (user_id, game, points, 1 if correct else 0, int(time.time())))
    conn.commit()
    return True


def guess(game, token, movie_id, user_id, card_fn, streak=0):
    state = unseal(token)
    if not state or state.get("g") != game:
        return None
    row = _row(state["m"])
    if not row:
        return None
    limit = _secs(game)
    elapsed = time.time() - state["t"]
    late = elapsed > limit + 5
    seconds_left = max(0, int(limit - elapsed))
    allowed = ALLOWED.get(state["mo"], 3)
    correct = not late and movie_id is not None and int(movie_id) == state["m"]
    misses = state["n"] + (0 if correct else 1)
    over = correct or late or misses >= allowed
    if over:
        guess_no = state["n"] + 1
        pts, diff = _points(state, row, guess_no, seconds_left, streak) if correct else (0, _difficulty(row))
        out = {"correct": correct, "round_over": True, "points": pts, "answer": _answer(row, card_fn),
               "timed_out": late, "saved": _save(user_id, game, pts, correct),
               "hint": _hint(state, row, allowed), "seconds_left": seconds_left}
        if correct:
            out["breakdown"] = {"guess_number": guess_no, "seconds_left": seconds_left, "difficulty_factor": diff,
                                "streak": max(0, int(streak or 0)), "mode": state["mo"]}
        return out
    state["n"] = misses
    return {"correct": False, "round_over": False, "round_token": seal(state), "hint": _hint(state, row, misses),
            "seconds_left": max(1, seconds_left), "guesses_left": allowed - misses}


def end(game, token, card_fn):
    state = unseal(token)
    if not state or state.get("g") != game:
        return None
    row = _row(state["m"])
    return {"correct": False, "round_over": True, "points": 0, "skipped": True, "saved": False,
            "answer": _answer(row, card_fn) if row else None}


def me(game, user_id):
    ensure()
    if not user_id:
        return {"total_points": 0, "rounds": 0, "correct": 0}
    r = db.connect().execute("SELECT COALESCE(SUM(points),0) p, COUNT(*) n, COALESCE(SUM(correct),0) c FROM game_scores WHERE user_id=? AND game=?",
                             (user_id, game)).fetchone()
    w = db.connect().execute("SELECT COALESCE(SUM(points),0) FROM game_scores WHERE user_id=? AND game=? AND created_at>=?",
                             (user_id, game, int(time.time()) - 7 * 86400)).fetchone()[0]
    return {"total_points": r["p"], "points": r["p"], "week_points": w, "rounds": r["n"], "correct": r["c"]}


def leaderboard(game, period, user_id=None):
    ensure()
    period = "all" if period == "all" else "week"
    since = int(time.time()) - 7 * 86400 if period == "week" else 0
    rows = db.connect().execute("""SELECT g.user_id, COALESCE(u.username, 'Spelare') name, SUM(g.points) p
                                   FROM game_scores g LEFT JOIN users u ON u.id = g.user_id
                                   WHERE g.game=? AND g.created_at >= ? GROUP BY g.user_id
                                   HAVING SUM(g.points) > 0 ORDER BY p DESC""",
                                (game, since)).fetchall()
    allrows = [{"rank": i + 1, "display_name": r["name"], "username": r["name"], "points": r["p"],
                "is_me": bool(user_id) and r["user_id"] == user_id} for i, r in enumerate(rows)]
    mine = next((r for r in allrows if r["is_me"]), None)
    return {"period": period, "rows": allrows[:20], "me": mine}
