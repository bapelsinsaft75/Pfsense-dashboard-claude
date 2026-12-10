"""Gemensamt filmval: flera personer swipar på samma kortlek och ser vilka titlar alla gillar (matchningar).

En omgång kan också bokas in som en filmkväll: med datum och tid, inbjudna (som får push), en tid då röstningen
stänger och en vinnare som visas i kalendern och kan startas direkt."""
import asyncio
import datetime as dt
import json
import logging
import random
import secrets
import time

from . import config, db

log = logging.getLogger("app.swipe")

DECK_SIZE = 40
TTL = 24 * 3600
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
MEDIA = {"movie": "Filmer", "tv": "Serier", "both": "Filmer och serier"}
NIGHT_AFTER = 6 * 3600        # en inbokad kväll går att öppna så här länge efter starttiden
MAX_AHEAD = 60 * 86400        # längst fram man kan boka
RSVP = {"yes": "Kommer", "maybe": "Kanske", "no": "Kan inte"}
WD = ["mån", "tis", "ons", "tor", "fre", "lör", "sön"]
MON = ["jan", "feb", "mars", "apr", "maj", "juni", "juli", "aug", "sep", "okt", "nov", "dec"]


def _local(ts):
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.fromtimestamp(ts, ZoneInfo(config.TZ))
    except Exception:  # noqa: BLE001
        return dt.datetime.fromtimestamp(ts)


def when_text(ts):
    """T.ex. "fre 12 dec 20:00" i serverns tidszon (Europe/Stockholm)."""
    d = _local(ts)
    return f"{WD[d.weekday()]} {d.day} {MON[d.month - 1]} {d:%H:%M}"


def _expires(s):
    return (s["starts_at"] + NIGHT_AFTER) if s["starts_at"] else s["created_at"] + TTL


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


def create(user_id, plex_lids, source, media, genres, exclude, night=None):
    """night = {"title", "starts_at", "closes_at", "invite": [user_id, ...]} för en inbokad filmkväll."""
    now = int(time.time())
    if night:
        night = _check_night(night, now, user_id)
    source = "plex" if source == "plex" else "all"
    media = media if media in MEDIA else "movie"
    genres = [str(g)[:40] for g in (genres or [])][:6]
    deck = build_deck(plex_lids, source, media, genres, exclude)
    if len(deck) < 5:
        raise ValueError("För få titlar matchar – välj fler genrer eller en annan källa.")
    code = _code()
    conn = db.connect()
    conn.execute("""INSERT INTO swipe_sessions(code, created_by, created_at, source, media, genres, deck,
                                               title, starts_at, closes_at, status, pushed)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                 (code, user_id, now, source, media, json.dumps(genres), json.dumps(deck),
                  night["title"] if night else None, night["starts_at"] if night else None,
                  night["closes_at"] if night else None, "open" if night else None, "[]" if night else None))
    conn.execute("INSERT OR IGNORE INTO swipe_members(code, user_id, joined_at) VALUES(?,?,?)", (code, user_id, now))
    if night:
        conn.execute("INSERT OR IGNORE INTO swipe_invites(code, user_id, invited_at, rsvp) VALUES(?,?,?,?)",
                     (code, user_id, now, "yes"))
        for uid in night["invite"]:
            conn.execute("INSERT OR IGNORE INTO swipe_invites(code, user_id, invited_at) VALUES(?,?,?)", (code, uid, now))
    conn.commit()
    return code


def _check_night(night, now, user_id):
    try:
        starts = int(night.get("starts_at") or 0)
        closes = int(night.get("closes_at") or 0) or starts - 3600
    except (TypeError, ValueError):
        raise ValueError("Ogiltig tid.")
    if starts < now + 15 * 60:
        raise ValueError("Välj en starttid minst en kvart fram i tiden.")
    if starts > now + MAX_AHEAD:
        raise ValueError("Det går att boka högst 60 dagar fram.")
    closes = max(now + 10 * 60, min(closes, starts))
    title = (str(night.get("title") or "").strip() or "Filmkväll")[:60]
    valid = {p["id"] for p in people(user_id)}
    invite = [int(i) for i in (night.get("invite") or []) if str(i).isdigit() and int(i) in valid][:11]
    return {"title": title, "starts_at": starts, "closes_at": closes, "invite": invite}


def people(user_id):
    """Konton som går att bjuda in (aktiva och inloggade någon gång), utom en själv."""
    rows = db.connect().execute("""SELECT id, username, thumb FROM users WHERE id<>? AND COALESCE(blocked,0)=0
                                   AND COALESCE(disabled,0)=0 AND last_login IS NOT NULL
                                   ORDER BY lower(username)""", (user_id,)).fetchall()
    return [{"id": r["id"], "name": r["username"], "thumb": r["thumb"]} for r in rows]


def audience(code, exclude=()):
    """Alla som hör till kvällen (inbjudna och de som gått med), utom de som tackat nej."""
    conn = db.connect()
    ids = {r[0] for r in conn.execute("SELECT user_id FROM swipe_members WHERE code=?", (code,))}
    ids |= {r[0] for r in conn.execute("SELECT user_id FROM swipe_invites WHERE code=?", (code,))}
    ids -= {r[0] for r in conn.execute("SELECT user_id FROM swipe_invites WHERE code=? AND rsvp='no'", (code,))}
    return sorted(ids - set(exclude))


def voting_open(s):
    if not s["starts_at"]:
        return True
    return (s["status"] or "open") == "open" and time.time() < s["closes_at"]


def get_session(code):
    r = db.connect().execute("SELECT * FROM swipe_sessions WHERE code=?", ((code or "").upper(),)).fetchone()
    if not r or time.time() > _expires(r):
        return None
    return r


def join(code, user_id):
    s = get_session(code)
    if not s or s["status"] == "cancelled":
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
    if not s or movie_id not in json.loads(s["deck"]) or not voting_open(s):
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
    night = None
    if s["starts_at"]:
        inv = conn.execute("""SELECT i.user_id, i.rsvp, u.username, u.thumb FROM swipe_invites i
                              JOIN users u ON u.id=i.user_id WHERE i.code=? ORDER BY i.invited_at, lower(u.username)""",
                           (s["code"],)).fetchall()
        night = {"title": s["title"], "starts_at": s["starts_at"], "closes_at": s["closes_at"],
                 "when": when_text(s["starts_at"]), "status": s["status"] or "open", "voting_open": voting_open(s),
                 "winner": s["winner"], "winner_rating_key": rating_key(s["winner"]),
                 "my_rsvp": next((i["rsvp"] for i in inv if i["user_id"] == user_id), None),
                 "invites": [{"id": i["user_id"], "name": i["username"], "thumb": i["thumb"], "rsvp": i["rsvp"],
                              "joined": i["user_id"] in ids, "me": i["user_id"] == user_id} for i in inv]}
    return {
        "night": night,
        "code": s["code"], "media": s["media"], "media_label": MEDIA.get(s["media"], ""), "source": s["source"],
        "genres": json.loads(s["genres"] or "[]"), "created_at": s["created_at"], "expires_at": _expires(s),
        "is_owner": s["created_by"] == user_id, "joined": user_id in ids,
        "members": [{"id": m["user_id"], "name": m["username"], "thumb": m["thumb"], "done": done.get(m["user_id"], 0),
                     "me": m["user_id"] == user_id} for m in members],
        "deck": cards, "total": len(deck), "mine": {str(k): v for k, v in mine.items()},
        "matches": matches, "almost": almost,
        "yes_count": {str(k): len(v & ids) for k, v in yes.items()},
    }


def my_sessions(user_id):
    """Pågående omgångar och kommande kvällar som man är med i eller inbjuden till."""
    conn = db.connect()
    now = int(time.time())
    rows = conn.execute("""SELECT s.code, s.media, s.source, s.created_at, s.title, s.starts_at, s.status, s.winner,
                              (SELECT COUNT(*) FROM swipe_members WHERE code=s.code) members,
                              (SELECT rsvp FROM swipe_invites WHERE code=s.code AND user_id=?) rsvp
                           FROM swipe_sessions s
                           WHERE (EXISTS(SELECT 1 FROM swipe_members WHERE code=s.code AND user_id=?)
                                  OR EXISTS(SELECT 1 FROM swipe_invites WHERE code=s.code AND user_id=?))
                             AND ((s.starts_at IS NULL AND s.created_at > ?) OR s.starts_at > ?)
                             AND COALESCE(s.status,'') <> 'cancelled'
                           ORDER BY COALESCE(s.starts_at, s.created_at) DESC LIMIT 20""",
                        (user_id, user_id, user_id, now - TTL, now - NIGHT_AFTER)).fetchall()
    return [{"code": r["code"], "media_label": MEDIA.get(r["media"], ""), "source": r["source"],
             "created_at": r["created_at"], "members": r["members"], "title": r["title"], "starts_at": r["starts_at"],
             "when": when_text(r["starts_at"]) if r["starts_at"] else None, "status": r["status"], "rsvp": r["rsvp"]}
            for r in rows]


# ------------------------------------------------------------------ inbokade filmkvällar

def rating_key(movie_id):
    if not movie_id:
        return None
    r = db.connect().execute("SELECT rating_key FROM plex_library WHERE tmdb_id=?", (movie_id,)).fetchone()
    return r[0] if r else None


def pick_winner(code):
    """Vinnaren: en titel alla sagt ja till går först, sedan flest ja-röster och till sist högst betyg."""
    conn = db.connect()
    s = conn.execute("SELECT deck FROM swipe_sessions WHERE code=?", (code,)).fetchone()
    if not s:
        return None
    deck = json.loads(s["deck"])
    members = {r[0] for r in conn.execute("SELECT user_id FROM swipe_members WHERE code=?", (code,))}
    yes = {}
    for v in conn.execute("SELECT user_id, movie_id FROM swipe_votes WHERE code=? AND vote=1", (code,)):
        if v["user_id"] in members:
            yes[v["movie_id"]] = yes.get(v["movie_id"], 0) + 1
    if not yes:
        return None
    score = {r["id"]: r["vote_average"] or 0 for r in conn.execute(
        "SELECT id, vote_average FROM movies WHERE id IN (%s)" % ",".join(str(int(i)) for i in yes))}
    best = max((m for m in deck if m in yes), key=lambda m: (yes[m] >= len(members), yes[m], score.get(m, 0)))
    return best


def decide(code, user_id=None):
    """Stäng röstningen och utse vinnaren. Med user_id: bara den som bokat får stänga i förtid."""
    s = get_session(code)
    if not s or not s["starts_at"] or (s["status"] or "open") != "open":
        return None
    if user_id is not None and s["created_by"] != user_id:
        raise PermissionError("Bara den som bokat kvällen kan stänga röstningen.")
    winner = pick_winner(s["code"])
    conn = db.connect()
    conn.execute("UPDATE swipe_sessions SET status='decided', winner=?, closes_at=MIN(closes_at, ?) WHERE code=?",
                 (winner, int(time.time()), s["code"]))
    conn.commit()
    return get_session(s["code"])


def set_rsvp(code, user_id, answer):
    s = get_session(code)
    if not s or not s["starts_at"] or answer not in RSVP:
        return False
    conn = db.connect()
    conn.execute("""INSERT INTO swipe_invites(code, user_id, invited_at, rsvp) VALUES(?,?,?,?)
                    ON CONFLICT(code, user_id) DO UPDATE SET rsvp=excluded.rsvp""",
                 (s["code"], user_id, int(time.time()), answer))
    conn.commit()
    return True


def cancel(code, user_id):
    s = get_session(code)
    if not s or not s["starts_at"]:
        return None
    if s["created_by"] != user_id:
        raise PermissionError("Bara den som bokat kvällen kan ställa in den.")
    conn = db.connect()
    conn.execute("UPDATE swipe_sessions SET status='cancelled' WHERE code=?", (s["code"],))
    conn.commit()
    return s


def nights_for_user(user_id, since):
    """Kvällar för kalendern (från och med since, unixtid)."""
    conn = db.connect()
    rows = conn.execute("""SELECT s.*, i.rsvp FROM swipe_sessions s
                           LEFT JOIN swipe_invites i ON i.code=s.code AND i.user_id=?
                           WHERE s.starts_at IS NOT NULL AND s.starts_at >= ? AND COALESCE(s.status,'') <> 'cancelled'
                             AND (i.user_id IS NOT NULL OR EXISTS(SELECT 1 FROM swipe_members WHERE code=s.code AND user_id=?))
                           ORDER BY s.starts_at""", (user_id, since, user_id)).fetchall()
    wins = {}
    ids = [r["winner"] for r in rows if r["winner"]]
    if ids:
        wins = {m["id"]: m for m in conn.execute(
            "SELECT id, title, poster_path FROM movies WHERE id IN (%s)" % ",".join(str(int(i)) for i in ids))}
    out = []
    for r in rows:
        w = wins.get(r["winner"])
        loc = _local(r["starts_at"])
        out.append({"kind": "night", "code": r["code"], "date": loc.date().isoformat(), "time": f"{loc:%H:%M}",
                    "starts_at": r["starts_at"], "closes_at": r["closes_at"], "title": r["title"] or "Filmkväll",
                    "status": r["status"] or "open", "voting_open": voting_open(r), "rsvp": r["rsvp"],
                    "winner": r["winner"], "winner_title": w["title"] if w else None,
                    "poster": w["poster_path"] if w else None, "rating_key": rating_key(r["winner"]),
                    "is_owner": r["created_by"] == user_id})
    return out


# ------------------------------------------------------------------ push-notiser för kvällarna

def _pushed(s):
    return set(db.jl(s["pushed"]))


def _mark(code, key):
    conn = db.connect()
    s = conn.execute("SELECT pushed FROM swipe_sessions WHERE code=?", (code,)).fetchone()
    done = set(db.jl(s["pushed"] if s else None)) | {key}
    conn.execute("UPDATE swipe_sessions SET pushed=? WHERE code=?", (json.dumps(sorted(done)), code))
    conn.commit()


def _title(movie_id):
    r = db.connect().execute("SELECT title FROM movies WHERE id=?", (movie_id,)).fetchone() if movie_id else None
    return r[0] if r else None


async def push_invite(code, inviter_name):
    from . import webpush
    s = get_session(code)
    if not s or "invite" in _pushed(s):
        return
    _mark(s["code"], "invite")
    await webpush.notify_users(audience(s["code"], exclude=[s["created_by"]]),
                               f"🍿 {s['title']} {when_text(s['starts_at'])}",
                               f"{inviter_name} bjuder in – swipa på kandidaterna före {_local(s['closes_at']):%H:%M}"
                               + ("" if _local(s["closes_at"]).date() == _local(s["starts_at"]).date()
                                  else " " + when_text(s["closes_at"]).rsplit(" ", 1)[0]) + ".",
                               f"/swipe/{s['code']}", f"night-{s['code']}")


async def push_decided(s):
    from . import webpush
    _mark(s["code"], "decided")
    t = _title(s["winner"])
    body = (f"Det blir {t}! Vi ses {when_text(s['starts_at'])}." if t
            else "Ingen titel fick något ja – öppna och välj tillsammans.")
    await webpush.notify_users(audience(s["code"]), f"🎬 {s['title']}: vinnaren är klar", body,
                               f"/swipe/{s['code']}", f"night-{s['code']}")


async def run_due():
    """Körs med jämna mellanrum: påminnelse, avgörande och startnotis för inbokade kvällar."""
    from . import webpush
    now = int(time.time())
    conn = db.connect()
    rows = conn.execute("""SELECT * FROM swipe_sessions WHERE starts_at IS NOT NULL AND starts_at > ?
                           AND COALESCE(status,'') IN ('open','decided')""", (now - NIGHT_AFTER,)).fetchall()
    for s in rows:
        done = _pushed(s)
        code = s["code"]
        if s["status"] == "open":
            if now >= s["closes_at"]:
                s2 = decide(code)
                if s2 and "decided" not in done:
                    await push_decided(s2)
                continue
            # Påminnelse 3 h innan röstningen stänger, till dem som inte swipat klart (om det finns gott om tid)
            if "remind" not in done and now >= s["closes_at"] - 3 * 3600 and s["closes_at"] - s["created_at"] > 5 * 3600:
                _mark(code, "remind")
                total = len(json.loads(s["deck"]))
                votes = {r[0]: r[1] for r in conn.execute(
                    "SELECT user_id, COUNT(*) FROM swipe_votes WHERE code=? GROUP BY user_id", (code,))}
                lazy = [u for u in audience(code) if votes.get(u, 0) < total]
                if lazy:
                    await webpush.notify_users(lazy, f"⏳ {s['title']}: röstningen stänger snart",
                                               f"Swipa klart före {_local(s['closes_at']):%H:%M} så räknas dina röster.",
                                               f"/swipe/{code}", f"night-{code}")
        elif s["status"] == "decided":
            if "decided" not in done:
                await push_decided(s)
            if "start" not in done and now >= s["starts_at"] - 5 * 60 and now < s["starts_at"] + 3600:
                _mark(code, "start")
                t = _title(s["winner"])
                await webpush.notify_users(audience(code), f"🍿 Dags för {s['title']}!",
                                           f"Tryck för att starta {t}." if t else "Tryck för att öppna kvällen.",
                                           f"/swipe/{code}?play=1", f"night-{code}")


async def loop():
    await asyncio.sleep(60)
    while True:
        try:
            from . import bg
            await bg.run_isolated(run_due)  # egen tråd och anslutning, så att appen aldrig väntar på skrivlåset
            from . import plexcoll
            await bg.run_isolated(plexcoll.cleanup)
        except Exception as ex:  # noqa: BLE001
            log.warning("Filmkvällsjobbet misslyckades: %s", ex)
        await asyncio.sleep(120)
