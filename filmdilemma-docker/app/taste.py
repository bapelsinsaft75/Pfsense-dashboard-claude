"""Smaktest (fyller på profilen som För dig utgår från) och smakposter (bild på favoritfilmer)."""
import json
import time
from collections import Counter

from . import db, recs, userlists
from .riddle import GENRE_SV
from .serializers import poster_url

TEST_SIZE = 18
ANSWERS = {"love": 9.0, "like": 7.0}      # betyg som sätts (om man inte redan betygsatt filmen)


def _jl(v):
    try:
        return json.loads(v) if v else []
    except ValueError:
        return []


def test_cards(user_id, size=TEST_SIZE):
    """Välkända filmer som personen inte betygsatt, sett eller dolt, spridda över genrer och årtionden."""
    conn = db.connect()
    skip = {r[0] for r in conn.execute("""SELECT movie_id FROM ratings WHERE user_id=:u UNION SELECT movie_id FROM watched WHERE user_id=:u
                                          UNION SELECT movie_id FROM rec_hidden WHERE user_id=:u""", {"u": user_id})}
    rows = conn.execute("""SELECT id, title, year, genres, poster_path, overview FROM movies WHERE id < ? AND vote_count >= 3000
                           AND poster_path IS NOT NULL AND year IS NOT NULL ORDER BY vote_count DESC LIMIT 600""",
                        (db.TV_OFFSET,)).fetchall()
    out, gcount, dcount = [], Counter(), Counter()
    for r in rows:
        if r["id"] in skip:
            continue
        g = (_jl(r["genres"]) or ["?"])[0]
        dec = (r["year"] // 10) * 10
        if gcount[g] >= 3 or dcount[dec] >= 5:
            continue
        gcount[g] += 1
        dcount[dec] += 1
        out.append({"id": r["id"], "title": r["title"], "year": r["year"], "poster": poster_url(r["poster_path"], "w342"),
                    "genres": [GENRE_SV.get(x, x) for x in _jl(r["genres"])[:3]], "overview": (r["overview"] or "")[:220]})
        if len(out) >= size:
            break
    done = conn.execute("SELECT COUNT(*) FROM ratings WHERE user_id=?", (user_id,)).fetchone()[0]
    return {"cards": out, "rated": done}


def answer(user_id, movie_id, ans):
    movie_id = int(movie_id)
    conn = db.connect()
    if not conn.execute("SELECT 1 FROM movies WHERE id=?", (movie_id,)).fetchone():
        raise ValueError("Okänd film.")
    if ans in ANSWERS:
        conn.execute("INSERT OR IGNORE INTO ratings(user_id,movie_id,rating) VALUES(?,?,?)", (user_id, movie_id, ANSWERS[ans]))
        conn.execute("INSERT OR IGNORE INTO watched(user_id,movie_id) VALUES(?,?)", (user_id, movie_id))
        conn.execute("DELETE FROM rec_hidden WHERE user_id=? AND movie_id=?", (user_id, movie_id))
    elif ans == "dislike":
        conn.execute("INSERT OR IGNORE INTO rec_hidden(user_id, movie_id, created_at) VALUES(?,?,?)",
                     (user_id, movie_id, int(time.time())))
    elif ans != "skip":
        raise ValueError("Okänt svar.")
    conn.commit()
    if ans != "skip":
        recs.invalidate(user_id)
    return {"ok": True}


def poster_data(user_id, source="top", list_id=None, ids=None, count=9):
    """Filmerna till smakpostern: högst betyg, en egen lista eller utvalda titlar."""
    count = max(4, min(16, int(count or 9)))
    conn = db.connect()
    if source == "list" and list_id:
        if not userlists.can_view(int(list_id), user_id):
            raise ValueError("Listan finns inte.")
        mids = [r[0] for r in conn.execute("SELECT movie_id FROM user_list_movies WHERE list_id=? ORDER BY rank",
                                           (int(list_id) - userlists.BASE,))]
    elif source == "pick" and ids:
        mids = [int(i) for i in ids][:16]
    else:
        mids = [r[0] for r in conn.execute("SELECT movie_id FROM ratings WHERE user_id=? ORDER BY rating DESC, created_at DESC LIMIT 40",
                                           (user_id,))]
    rows = {r["id"]: r for r in conn.execute(
        "SELECT id, title, year, genres, poster_path FROM movies WHERE id IN (%s)" % ",".join(str(int(m)) for m in mids))} if mids else {}
    items = [rows[m] for m in mids if m in rows and rows[m]["poster_path"]][:count]
    genres = Counter(g for r in items for g in _jl(r["genres"]))
    decades = Counter((r["year"] // 10) * 10 for r in items if r["year"])
    tags = [GENRE_SV.get(g, g) for g, _ in genres.most_common(2)]
    if decades:
        tags.append("%d-tal" % decades.most_common(1)[0][0])
    return {"items": [{"id": r["id"], "title": r["title"], "year": r["year"], "poster_path": r["poster_path"]} for r in items],
            "tags": tags}
