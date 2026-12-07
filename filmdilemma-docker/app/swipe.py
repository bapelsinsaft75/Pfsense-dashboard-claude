"""Gemensamt filmval: flera personer swipar på samma kortlek och ser vilka titlar alla gillar (matchningar)."""
import json
import random
import secrets
import time

from . import db

DECK_SIZE = 40
TTL = 24 * 3600
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
MEDIA = {"movie": "Filmer", "tv": "Serier", "both": "Filmer och serier"}


def _code():
    conn = db.connect()
    for _ in range(20):
        c = "".join(secrets.choice(ALPHABET) for _ in range(5))
        if not conn.execute("SELECT 1 FROM swipe_sessions WHERE code=?", (c,)).fetchone():
            return c
    raise RuntimeError("Kunde inte skapa en kod")


def build_deck(plex_lids, source, media, genres, exclude):
    conn = db.connect()
    where, args = ["poster_path IS NOT NULL"], []
    if media == "movie":
        where.append("COALESCE(media_type,'movie')='movie'")
    elif media == "tv":
        where.append("media_type='tv'")
    if source == "plex":
        ids = list(plex_lids)
        if not ids:
            return []
        where.append("id IN (%s)" % ",".join(str(int(i)) for i in ids))
    else:
        where.append("vote_count >= 400 AND vote_average >= 6.3")
    if genres:
        where.append("(" + " OR ".join("genres LIKE ?" for _ in genres) + ")")
        args += [f'%"{g}"%' for g in genres]
    if exclude:
        where.append("id NOT IN (%s)" % ",".join(str(int(i)) for i in exclude))
    rows = conn.execute(f"SELECT id, vote_average, vote_count, popularity FROM movies WHERE {' AND '.join(where)}",
                        args).fetchall()
    rnd = random.Random()
    # Bra och kända titlar först, men med slump så att två kortlekar inte blir likadana
    scored = sorted(rows, key=lambda r: -((r["vote_average"] or 5) + min(2.0, (r["vote_count"] or 0) / 3000)
                                          + rnd.random() * 2.5))
    return [r["id"] for r in scored[:DECK_SIZE]]


def create(user_id, plex_lids, source, media, genres, exclude):
    source = "plex" if source == "plex" else "all"
    media = media if media in MEDIA else "movie"
    genres = [str(g)[:40] for g in (genres or [])][:6]
    deck = build_deck(plex_lids, source, media, genres, exclude)
    if len(deck) < 5:
        raise ValueError("För få titlar matchar – välj fler genrer eller en annan källa.")
    code = _code()
    conn = db.connect()
    now = int(time.time())
    conn.execute("""INSERT INTO swipe_sessions(code, created_by, created_at, source, media, genres, deck)
                    VALUES(?,?,?,?,?,?,?)""", (code, user_id, now, source, media, json.dumps(genres), json.dumps(deck)))
    conn.execute("INSERT OR IGNORE INTO swipe_members(code, user_id, joined_at) VALUES(?,?,?)", (code, user_id, now))
    conn.commit()
    return code


def get_session(code):
    r = db.connect().execute("SELECT * FROM swipe_sessions WHERE code=?", ((code or "").upper(),)).fetchone()
    if not r or time.time() - r["created_at"] > TTL:
        return None
    return r


def join(code, user_id):
    s = get_session(code)
    if not s:
        return False
    conn = db.connect()
    n = conn.execute("SELECT COUNT(*) FROM swipe_members WHERE code=?", (s["code"],)).fetchone()[0]
    if n >= 12 and not conn.execute("SELECT 1 FROM swipe_members WHERE code=? AND user_id=?", (s["code"], user_id)).fetchone():
        raise ValueError("Sessionen är full (högst 12 personer).")
    conn.execute("INSERT OR IGNORE INTO swipe_members(code, user_id, joined_at) VALUES(?,?,?)",
                 (s["code"], user_id, int(time.time())))
    conn.commit()
    return True


def vote(code, user_id, movie_id, yes):
    s = get_session(code)
    if not s or movie_id not in json.loads(s["deck"]):
        return False
    conn = db.connect()
    if not conn.execute("SELECT 1 FROM swipe_members WHERE code=? AND user_id=?", (s["code"], user_id)).fetchone():
        return False
    conn.execute("""INSERT INTO swipe_votes(code, user_id, movie_id, vote, at) VALUES(?,?,?,?,?)
                    ON CONFLICT(code, user_id, movie_id) DO UPDATE SET vote=excluded.vote, at=excluded.at""",
                 (s["code"], user_id, movie_id, 1 if yes else 0, int(time.time())))
    conn.commit()
    return True


def state(code, user_id, card_fn):
    """Allt sidan behöver: kortleken, vad jag röstat, deltagarna och matchningarna."""
    s = get_session(code)
    if not s:
        return None
    conn = db.connect()
    deck = json.loads(s["deck"])
    members = conn.execute("""SELECT m.user_id, u.username, u.thumb FROM swipe_members m JOIN users u ON u.id=m.user_id
                              WHERE m.code=? ORDER BY m.joined_at""", (s["code"],)).fetchall()
    votes = conn.execute("SELECT user_id, movie_id, vote FROM swipe_votes WHERE code=?", (s["code"],)).fetchall()
    mine = {v["movie_id"]: v["vote"] for v in votes if v["user_id"] == user_id}
    done = {}
    yes = {}
    for v in votes:
        done[v["user_id"]] = done.get(v["user_id"], 0) + 1
        if v["vote"]:
            yes.setdefault(v["movie_id"], set()).add(v["user_id"])
    ids = {m["user_id"] for m in members}
    n = len(ids)
    cards = card_fn(deck)
    matches, almost = [], []
    for mid in deck:
        who = yes.get(mid, set()) & ids
        if n >= 2 and len(who) == n:
            matches.append(mid)
        elif n >= 3 and len(who) == n - 1:
            almost.append(mid)
        elif n == 1 and who:
            matches.append(mid)
    return {
        "code": s["code"], "media": s["media"], "media_label": MEDIA.get(s["media"], ""), "source": s["source"],
        "genres": json.loads(s["genres"] or "[]"), "created_at": s["created_at"], "expires_at": s["created_at"] + TTL,
        "is_owner": s["created_by"] == user_id, "joined": user_id in ids,
        "members": [{"id": m["user_id"], "name": m["username"], "thumb": m["thumb"], "done": done.get(m["user_id"], 0),
                     "me": m["user_id"] == user_id} for m in members],
        "deck": cards, "total": len(deck), "mine": {str(k): v for k, v in mine.items()},
        "matches": matches, "almost": almost,
        "yes_count": {str(k): len(v & ids) for k, v in yes.items()},
    }


def my_sessions(user_id):
    conn = db.connect()
    rows = conn.execute("""SELECT s.code, s.media, s.source, s.created_at,
                              (SELECT COUNT(*) FROM swipe_members WHERE code=s.code) members
                           FROM swipe_sessions s JOIN swipe_members m ON m.code=s.code AND m.user_id=?
                           WHERE s.created_at > ? ORDER BY s.created_at DESC LIMIT 10""",
                        (user_id, int(time.time()) - TTL)).fetchall()
    return [{"code": r["code"], "media_label": MEDIA.get(r["media"], ""), "source": r["source"],
             "created_at": r["created_at"], "members": r["members"]} for r in rows]
