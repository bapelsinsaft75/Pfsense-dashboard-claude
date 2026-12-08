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
SECONDS = 60
ALLOWED = 3
_POOL = {"t": 0}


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


def _pick(game, recent):
    pool = _pool()
    ids = pool["plot"] if game == "plot-guess" else pool["all"]
    if game == "stills-guess":
        ensure()
        have = [r[0] for r in db.connect().execute("SELECT movie_id FROM movie_stills WHERE LENGTH(data) > 200")]
        have = [i for i in have if i in pool["meta"]]
        if len(have) >= 30 and random.random() < 0.7:
            ids = have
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


def _choices(row):
    pool = _pool()
    year, genres = row["year"] or 2000, _genres(row)
    sample = random.sample(pool["all"], min(len(pool["all"]), 3000))
    pick = [i for i in sample if i != row["id"] and abs(pool["meta"][i][0] - year) <= 12 and pool["meta"][i][1] & genres][:5]
    for i in sample:
        if len(pick) >= 5:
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
    d = db.jl(row["directors"]) or []
    return d[0] if d else None


def _plot_text(row, mask_fn):
    text = (row["overview"] or "").strip()
    sents = re.split(r"(?<=[.!?])\s+", text)
    out = " ".join(sents[:3])
    if len(out) > 380:
        out = out[:377].rsplit(" ", 1)[0] + " …"
    return re.sub(r"___(\s+___)+", "___", mask_fn(out, row))


async def round_(game, mode, recent, mask_fn):
    mode = "easy" if mode == "easy" else "hard"
    for _ in range(8):
        mid = _pick(game, recent)
        if not mid:
            return None
        row = _row(mid)
        if not row:
            continue
        extra = {}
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
            themes_all = {t.lower(): t for v in FILTER_GROUPS["theme_groups"]["groups"].values() for t in v}
            extra["genres"] = list(_genres(row))
            extra["sub_genres"] = [g for g in FILTER_GROUPS["subgenres"].get("parents", {}) if g.lower() in {k.lower() for k in kws}][:4]
            extra["themes"] = [themes_all[k.lower()] for k in kws if k.lower() in themes_all][:6] or kws[:6]
            if not extra["genres"]:
                continue
        state = {"g": game, "m": mid, "mo": mode, "n": 0, "t": int(time.time())}
        if "_all" in extra:
            state["s"] = extra.pop("_all")
        out = {"round_token": seal(state), "mode": mode, "guesses_allowed": ALLOWED, "seconds_limit": SECONDS,
               "hint": {}, "choices": _choices(row) if mode == "easy" else None, "needs_scope_choice": False}
        out.update(extra)
        return out
    return None


_KW = {}


def _has_keywords():
    if "ok" not in _KW:
        _KW["ok"] = bool(db.connect().execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='keywords'").fetchone())
    return _KW["ok"]


def _hint(state, row, misses):
    """Ledtrådar efter missar: hård nivå först decenniet (+ genrer), sedan regissören; lätt nivå direkt allt."""
    h = {}
    level = misses if state["mo"] == "hard" else (2 if misses else 0)
    if level >= 1 and row["year"]:
        h["decade"] = (row["year"] // 10) * 10
        h["genres"] = list(_genres(row))
    if level >= 2 and _director(row):
        h["director"] = _director(row)
    if state["g"] == "stills-guess" and state.get("s"):
        h["stills"] = [IMG + "w780" + p for p in state["s"][:1 + min(misses, 2)]]
    return h


def _answer(row, card_fn):
    c = card_fn(row)
    return {"id": row["id"], "name": row["title"], "year": row["year"], "poster_url": c.get("poster_url")}


def _points(state, guess_no):
    if state["mo"] == "easy":
        return 1
    return max(1, 4 - guess_no)


def _save(user_id, game, points, correct):
    if not user_id:
        return False
    ensure()
    conn = db.connect()
    conn.execute("INSERT INTO game_scores(user_id, game, points, correct, created_at) VALUES (?,?,?,?,?)",
                 (user_id, game, points, 1 if correct else 0, int(time.time())))
    conn.commit()
    return True


def guess(game, token, movie_id, user_id, card_fn):
    state = unseal(token)
    if not state or state.get("g") != game:
        return None
    row = _row(state["m"])
    if not row:
        return None
    late = time.time() - state["t"] > SECONDS + 10
    correct = not late and movie_id is not None and int(movie_id) == state["m"]
    misses = state["n"] + (0 if correct else 1)
    over = correct or late or misses >= ALLOWED
    if over:
        pts = _points(state, state["n"] + 1) if correct else 0
        return {"correct": correct, "round_over": True, "points": pts, "answer": _answer(row, card_fn),
                "timed_out": late, "saved": _save(user_id, game, pts, correct),
                "hint": _hint(state, row, ALLOWED)}
    state["n"] = misses
    return {"correct": False, "round_over": False, "round_token": seal(state), "hint": _hint(state, row, misses),
            "seconds_left": max(1, int(SECONDS - (time.time() - state["t"])))}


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
    return {"total_points": r["p"], "points": r["p"], "rounds": r["n"], "correct": r["c"]}


def leaderboard(game, period):
    ensure()
    since = time.time() - (7 * 86400 if period == "week" else 30 * 86400 if period == "month" else 10 ** 10)
    rows = db.connect().execute("""SELECT g.user_id, COALESCE(u.username, 'Spelare') name, SUM(g.points) p, COUNT(*) n
                                   FROM game_scores g LEFT JOIN users u ON u.id = g.user_id
                                   WHERE g.game=? AND g.created_at >= ? GROUP BY g.user_id ORDER BY p DESC LIMIT 20""",
                                (game, since)).fetchall()
    entries = [{"rank": i + 1, "username": r["name"], "display_name": r["name"], "points": r["p"], "score": r["p"], "rounds": r["n"]}
               for i, r in enumerate(rows)]
    return {"period": period, "entries": entries, "leaderboard": entries}
