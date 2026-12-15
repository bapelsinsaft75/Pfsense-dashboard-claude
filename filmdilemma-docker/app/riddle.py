"""Dagens filmgåta: samma film för alla varje dag. Varje gissning jämförs med svaret (år, genre, regi,
betyg, längd). Sex försök. Topplista per månad bland Filmkvälls användare.

Svaret skickas aldrig till webbläsaren förrän man löst gåtan eller gissat slut.
"""
import datetime as dt
import hashlib
import json
import time

from . import config, db
from .serializers import poster_url

MAX_GUESSES = 6
SCHEMA = """
CREATE TABLE IF NOT EXISTS riddle_days (
    day TEXT PRIMARY KEY,          -- YYYY-MM-DD (lokal tid)
    movie_id INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS riddle_plays (
    day TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    guesses TEXT NOT NULL DEFAULT '[]',   -- [movie_id, ...]
    solved INTEGER DEFAULT 0,
    done INTEGER DEFAULT 0,
    finished_at INTEGER,
    PRIMARY KEY (day, user_id)
);
"""
GENRE_SV = {"Action": "Action", "Adventure": "Äventyr", "Animation": "Animerat", "Comedy": "Komedi", "Crime": "Kriminal",
            "Documentary": "Dokumentär", "Drama": "Drama", "Family": "Familj", "Fantasy": "Fantasy", "History": "Historia",
            "Horror": "Skräck", "Music": "Musik", "Mystery": "Mysterium", "Romance": "Romantik",
            "Science Fiction": "Sci-fi", "TV Movie": "Tv-film", "Thriller": "Thriller", "War": "Krig", "Western": "Western"}


class RiddleError(Exception):
    pass


def init():
    conn = db.connect()
    conn.executescript(SCHEMA)
    conn.commit()


def today():
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo(config.TZ)).date()
    except Exception:  # noqa: BLE001
        return dt.date.today()


def _jl(v):
    try:
        return json.loads(v) if v else []
    except ValueError:
        return []


def _number(day):
    """Gåtans nummer: dagar sedan den första gåtan + 1."""
    conn = db.connect()
    first = conn.execute("SELECT MIN(day) FROM riddle_days").fetchone()[0] or day
    return (dt.date.fromisoformat(day) - dt.date.fromisoformat(first)).days + 1


def _pick(day):
    """Väljer dagens film: välkända filmer med regi och affisch, helst sådana som finns i Plex. Upprepas inte inom ett år."""
    conn = db.connect()
    base = """SELECT m.id FROM movies m %s WHERE m.id < ? AND m.vote_count >= ? AND m.poster_path IS NOT NULL
              AND m.directors IS NOT NULL AND m.directors <> '[]' AND m.genres IS NOT NULL AND m.year IS NOT NULL
              AND m.runtime > 0 ORDER BY m.id"""
    plex = [r[0] for r in conn.execute(base % "JOIN plex_library p ON p.tmdb_id = m.id", (db.TV_OFFSET, 800))]
    pool = plex if len(plex) >= 40 else [r[0] for r in conn.execute(base % "", (db.TV_OFFSET, 3000))]
    if not pool:
        pool = [r[0] for r in conn.execute(base % "", (db.TV_OFFSET, 200))]
    if not pool:
        raise RiddleError("Det finns inte tillräckligt med filmer för en filmgåta än.")
    since = (dt.date.fromisoformat(day) - dt.timedelta(days=365)).isoformat()
    used = {r[0] for r in conn.execute("SELECT movie_id FROM riddle_days WHERE day >= ?", (since,))}
    left = [m for m in pool if m not in used] or pool
    h = int(hashlib.sha256((day + ":" + (config.plex_client_id() or "")).encode()).hexdigest(), 16)
    return left[h % len(left)]


def answer_for(day):
    conn = db.connect()
    r = conn.execute("SELECT movie_id FROM riddle_days WHERE day=?", (day,)).fetchone()
    if r:
        return r[0]
    mid = _pick(day)
    conn.execute("INSERT OR IGNORE INTO riddle_days(day, movie_id) VALUES(?,?)", (day, mid))
    conn.commit()
    return conn.execute("SELECT movie_id FROM riddle_days WHERE day=?", (day,)).fetchone()[0]


def _movie(conn, mid):
    return conn.execute("SELECT id, title, year, genres, directors, vote_average, runtime, poster_path, cast_json, tagline "
                        "FROM movies WHERE id=?", (mid,)).fetchone()


def _cmp_num(g, a, ok_d, near_d):
    if g is None or a is None:
        return {"s": "no", "v": g}
    d = a - g
    s = "ok" if abs(d) <= ok_d else ("near" if abs(d) <= near_d else "no")
    return {"s": s, "v": g, "dir": None if s == "ok" else ("up" if d > 0 else "down")}


def compare(guess, ans):
    gg, ag = set(_jl(guess["genres"])), set(_jl(ans["genres"]))
    common = gg & ag
    gd, ad = set(_jl(guess["directors"])), set(_jl(ans["directors"]))
    g_rating = round(guess["vote_average"] or 0, 1)
    a_rating = round(ans["vote_average"] or 0, 1)
    return {
        "id": guess["id"], "title": guess["title"], "poster": poster_url(guess["poster_path"], "w92"),
        "correct": guess["id"] == ans["id"],
        "year": _cmp_num(guess["year"], ans["year"], 0, 5),
        "genre": {"s": "ok" if gg == ag else ("near" if common else "no"),
                  "v": [GENRE_SV.get(x, x) for x in (sorted(common) if common and gg != ag else sorted(gg))[:2]]},
        "director": {"s": "ok" if gd & ad else "no", "v": (sorted(gd & ad) or sorted(gd))[:1]},
        "rating": _cmp_num(g_rating, a_rating, 0.15, 0.5),
        "runtime": _cmp_num(guess["runtime"], ans["runtime"], 5, 15),
    }


def _hints(ans, n_wrong):
    """Ledtrådar efter 3 och 5 felgissningar."""
    out = []
    if n_wrong >= 3:
        cast = [c.get("name") for c in sorted(_jl(ans["cast_json"]), key=lambda c: c.get("order", 99)) if c.get("name")]
        if cast:
            out.append("Med " + cast[0])
    if n_wrong >= 5:
        t = ans["title"] or ""
        out.append("Titeln börjar på ”" + t[:1] + "” och har " + str(len(t.split())) + " ord")
    return out


def _play(conn, day, user_id):
    return conn.execute("SELECT * FROM riddle_plays WHERE day=? AND user_id=?", (day, user_id)).fetchone()


def _streak(conn, user_id, day):
    """Antal dagar i rad (till och med i dag eller i går) som gåtan lösts."""
    solved = {r[0] for r in conn.execute("SELECT day FROM riddle_plays WHERE user_id=? AND solved=1", (user_id,))}
    d = dt.date.fromisoformat(day)
    if d.isoformat() not in solved:
        d -= dt.timedelta(days=1)
    n = 0
    while d.isoformat() in solved:
        n += 1
        d -= dt.timedelta(days=1)
    return n


def state(user_id, day=None):
    day = day or today().isoformat()
    conn = db.connect()
    ans = _movie(conn, answer_for(day))
    p = _play(conn, day, user_id)
    gids = _jl(p["guesses"]) if p else []
    rows = []
    for g in gids:
        m = _movie(conn, g)
        if m:
            rows.append(compare(m, ans))
    done = bool(p and p["done"])
    out = {"day": day, "number": _number(day), "max": MAX_GUESSES, "guesses": rows, "done": done,
           "solved": bool(p and p["solved"]), "hints": [] if done else _hints(ans, len(rows)),
           "streak": _streak(conn, user_id, day)}
    if done:
        pl = conn.execute("SELECT rating_key FROM plex_library WHERE tmdb_id=?", (ans["id"],)).fetchone()
        out["answer"] = {"id": ans["id"], "title": ans["title"], "year": ans["year"], "poster": poster_url(ans["poster_path"], "w342"),
                         "directors": _jl(ans["directors"]), "genres": [GENRE_SV.get(x, x) for x in _jl(ans["genres"])],
                         "tagline": ans["tagline"], "rating_key": pl[0] if pl else None}
        out["share"] = share_text(out)
    return out


def guess(user_id, movie_id):
    day = today().isoformat()
    conn = db.connect()
    try:
        movie_id = int(movie_id)
    except (TypeError, ValueError) as e:
        raise RiddleError("Välj en film i listan.") from e
    if movie_id >= db.TV_OFFSET:
        raise RiddleError("Det är en serie – gåtan är en film.")
    m = _movie(conn, movie_id)
    if not m:
        raise RiddleError("Filmen finns inte här. Välj en film i listan.")
    ans_id = answer_for(day)
    p = _play(conn, day, user_id)
    gids = _jl(p["guesses"]) if p else []
    if p and p["done"]:
        raise RiddleError("Du har redan spelat dagens gåta. Ny gåta i morgon!")
    if movie_id in gids:
        raise RiddleError("Den har du redan gissat på.")
    gids.append(movie_id)
    solved = movie_id == ans_id
    done = solved or len(gids) >= MAX_GUESSES
    conn.execute("""INSERT INTO riddle_plays(day,user_id,guesses,solved,done,finished_at) VALUES(?,?,?,?,?,?)
                    ON CONFLICT(day,user_id) DO UPDATE SET guesses=excluded.guesses, solved=excluded.solved,
                    done=excluded.done, finished_at=excluded.finished_at""",
                 (day, user_id, json.dumps(gids), 1 if solved else 0, 1 if done else 0, int(time.time()) if done else None))
    conn.commit()
    return state(user_id, day)


def give_up(user_id):
    day = today().isoformat()
    conn = db.connect()
    answer_for(day)
    conn.execute("""INSERT INTO riddle_plays(day,user_id,guesses,solved,done,finished_at) VALUES(?,?,'[]',0,1,?)
                    ON CONFLICT(day,user_id) DO UPDATE SET done=1, finished_at=excluded.finished_at WHERE done=0""",
                 (day, user_id, int(time.time())))
    conn.commit()
    return state(user_id, day)


def share_text(st):
    sq = {"ok": "🟩", "near": "🟨", "no": "⬛"}
    lines = ["Filmkväll – dagens filmgåta #%d  %s/%d" % (st["number"], len(st["guesses"]) if st["solved"] else "X", MAX_GUESSES)]
    for g in st["guesses"]:
        lines.append("".join(sq[g[k]["s"]] for k in ("year", "genre", "director", "rating", "runtime")) + (" 🎬" if g["correct"] else ""))
    return "\n".join(lines)


def leaderboard(user_id, month=None):
    """Topplista för månaden: lösta, snitt antal gissningar (på lösta) och nuvarande svit."""
    import re
    if not (month and re.fullmatch(r"\d{4}-\d{2}", month)):
        month = today().isoformat()[:7]
    conn = db.connect()
    rows = conn.execute("""SELECT p.user_id, u.username, SUM(p.solved) solved, COUNT(*) played, p.guesses, p.solved s
                           FROM riddle_plays p JOIN users u ON u.id=p.user_id
                           WHERE p.day LIKE ? AND p.done=1 GROUP BY p.user_id""", (month + "%",)).fetchall()
    out = []
    for r in rows:
        gl = [len(_jl(x[0])) for x in conn.execute(
            "SELECT guesses FROM riddle_plays WHERE user_id=? AND day LIKE ? AND solved=1", (r["user_id"], month + "%"))]
        out.append({"name": r["username"], "solved": r["solved"] or 0, "played": r["played"],
                    "avg": round(sum(gl) / len(gl), 1) if gl else None,
                    "streak": _streak(conn, r["user_id"], today().isoformat()), "me": r["user_id"] == user_id})
    out.sort(key=lambda x: (-x["solved"], x["avg"] or 99, -x["streak"]))
    for i, x in enumerate(out):
        x["rank"] = i + 1
    return {"month": month, "rows": out[:30]}
