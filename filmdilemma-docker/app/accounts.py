"""Lokala konton (inloggning med e-post) som administratören skapar.

E-postkonton har inget eget Plex-konto. De bläddrar och tittar med serverns Plex-behörighet,
men deras tittarhistorik (fortsätt titta, sedda) sparas här och skickas inte till Plex,
så att administratörens egen historik i Plex inte påverkas.
"""
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import time

from . import db, security

MIN_PASSWORD = security.MIN_PASSWORD
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_DUMMY = None


class AccountError(ValueError):
    pass


def is_local(row):
    return bool(row) and (row["auth"] or "plex") == "local"


# ---------- Lösenord (scrypt, salt per konto) ----------

# N=2^15 (32 MiB minne per beräkning). Äldre hashar utan parametrar i strängen gjordes med N=2^14 och
# fungerar fortfarande; de räknas om med den nya nivån nästa gång personen loggar in (se needs_rehash).
SCRYPT_N = 2 ** 15
_OLD_N = 2 ** 14
_MAXMEM = 128 * 1024 * 1024


def _scrypt(pw, salt, n):
    return hashlib.scrypt((pw or "").encode(), salt=salt, n=n, r=8, p=1, dklen=32, maxmem=_MAXMEM)


def hash_password(pw):
    salt = secrets.token_bytes(16)
    return f"scrypt${SCRYPT_N}${salt.hex()}${_scrypt(pw, salt, SCRYPT_N).hex()}"


def _parse(stored):
    parts = (stored or "").split("$")
    if len(parts) == 3 and parts[0] == "scrypt":
        return _OLD_N, parts[1], parts[2]
    if len(parts) == 4 and parts[0] == "scrypt" and parts[1].isdigit():
        n = int(parts[1])
        if n in (2 ** 14, 2 ** 15, 2 ** 16, 2 ** 17):
            return n, parts[2], parts[3]
    raise ValueError("okänt format")


def check_password(pw, stored):
    try:
        n, salt, h = _parse(stored)
        calc = _scrypt(pw, bytes.fromhex(salt), n)
        return hmac.compare_digest(calc.hex(), h)
    except (ValueError, TypeError):
        return False


def needs_rehash(stored):
    try:
        return _parse(stored)[0] < SCRYPT_N
    except ValueError:
        return False


def authenticate(email, password):
    """Returnerar användaren vid rätt e-post och lösenord, annars None (samma tid oavsett varför)."""
    global _DUMMY
    email = (email or "").strip().lower()
    row = db.connect().execute("SELECT * FROM users WHERE auth='local' AND lower(email)=?", (email,)).fetchone() \
        if email else None
    if not row:
        if _DUMMY is None:
            _DUMMY = hash_password(secrets.token_hex(8))
        check_password(password, _DUMMY)          # jämn svarstid: avslöja inte vilka e-postadresser som finns
        return None
    if not check_password(password, row["password_hash"]):
        return None
    if needs_rehash(row["password_hash"]):
        # Rätt lösenord med gammal (svagare) hash: spara om med dagens nivå
        conn = db.connect()
        conn.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(password), row["id"]))
        conn.commit()
    return row


# ---------- Administration ----------

def _validate(name, email, password, user_id=None, need_password=True):
    name = (name or "").strip()
    email = (email or "").strip().lower()
    if not name or len(name) > 60:
        raise AccountError("Ange ett namn (högst 60 tecken).")
    if not _EMAIL.match(email) or len(email) > 200:
        raise AccountError("Ange en giltig e-postadress.")
    if need_password or password:
        problem = security.password_problem(password, name, email)
        if problem:
            raise AccountError(problem)
    clash = db.connect().execute("SELECT id FROM users WHERE lower(email)=? AND id IS NOT ?", (email, user_id)).fetchone()
    if clash:
        raise AccountError("Det finns redan ett konto med den e-postadressen.")
    return name, email


def _sections_value(sections):
    if sections is None:
        return None                                      # alla bibliotek
    keys = [str(k) for k in sections if str(k).isdigit()]
    return json.dumps(keys)


def _limit(v):
    try:
        return max(0, min(100, int(v)))
    except (TypeError, ValueError):
        return 3


def _limit_or_default(v):
    """Egen gräns (0–100) eller None = standardgränsen gäller."""
    if v is None or v == "" or v == "default":
        return None
    return _limit(v)


# ---------- Gräns för önskningar (per 7 dagar) ----------

DEFAULT_LIMIT = 3


def default_limit():
    """Standardgränsen för alla som inte är admin och inte har en egen gräns."""
    v = db.get_meta("req_default_week_limit")
    try:
        return max(0, min(100, int(v))) if v not in (None, "") else DEFAULT_LIMIT
    except ValueError:
        return DEFAULT_LIMIT


def set_default_limit(v):
    db.set_meta("req_default_week_limit", str(_limit(v)))


def set_req_limit(user_id, v):
    """Egen gräns för ett konto (None = standardgränsen)."""
    conn = db.connect()
    conn.execute("UPDATE users SET req_week_limit=? WHERE id=?", (_limit_or_default(v), user_id))
    conn.commit()


def migrate_limits():
    """En gång: konton som hade den gamla standarden 3 sparad följer nu standardgränsen i stället."""
    if db.get_meta("req_limit_default_migrated"):
        return
    conn = db.connect()
    conn.execute("UPDATE users SET req_week_limit=NULL WHERE req_week_limit=3")
    conn.commit()
    db.set_meta("req_limit_default_migrated", "1")


def effective_limit(user_row):
    if user_row["is_admin"]:
        return 0
    v = user_row["req_week_limit"]
    return v if v is not None else default_limit()


def create(admin_id, name, email, password, sections=None, is_admin=False, req_movies=False, req_tv=False,
           req_week_limit=None):
    name, email = _validate(name, email, password)
    conn = db.connect()
    # Lösenordet som administratören sätter är tillfälligt: personen väljer ett eget vid första inloggningen
    cur = conn.execute("""INSERT INTO users (username, email, is_admin, auth, password_hash, local_sections,
                          created_by, verified_at, must_change_password) VALUES (?,?,?,'local',?,?,?,?,1)""",
                       (name, email, 1 if is_admin else 0, hash_password(password), _sections_value(sections),
                        admin_id, int(time.time())))
    conn.execute("UPDATE users SET req_movies=?, req_tv=?, req_week_limit=? WHERE id=?",
                 (1 if req_movies else 0, 1 if req_tv else 0, _limit_or_default(req_week_limit), cur.lastrowid))
    conn.commit()
    return cur.lastrowid


def update(user_id, name=None, email=None, password=None, sections="keep", disabled=None, is_admin=None, acting_id=None,
           requests=None, site_perms=None):
    conn = db.connect()
    try:
        _update(conn, user_id, name, email, password, sections, disabled, is_admin, acting_id, requests, site_perms)
        conn.commit()
    except BaseException:
        # Inget får sparas till hälften (anslutningen är per tråd och skulle annars hålla skrivlåset)
        conn.rollback()
        raise


def _update(conn, user_id, name, email, password, sections, disabled, is_admin, acting_id, requests, site_perms):
    row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if not row:
        raise AccountError("Kontot finns inte.")
    if not is_local(row):
        return _update_plex(conn, row, is_admin, acting_id, sections, requests, site_perms)
    # Alla kontroller före första ändringen
    if acting_id == user_id and (disabled or is_admin is False):
        raise AccountError("Du kan inte stänga av eller ta bort admin från ditt eget konto.")
    name, email = _validate(name if name is not None else row["username"],
                            email if email is not None else row["email"], password, user_id, need_password=False)
    pw_hash = hash_password(password) if password else None
    conn.execute("UPDATE users SET username=?, email=? WHERE id=?", (name, email, user_id))
    if pw_hash:
        # Nytt tillfälligt lösenord från administratören: logga ut överallt och glöm betrodda enheter,
        # eget lösenord väljs vid inloggning
        conn.execute("UPDATE users SET password_hash=?, must_change_password=1 WHERE id=?", (pw_hash, user_id))
        conn.execute("DELETE FROM refresh_tokens WHERE user_id=?", (user_id,))
        conn.execute("DELETE FROM mfa_trusted WHERE user_id=?", (user_id,))
        security.clear_sql(conn, row["email"])
    if sections != "keep":
        conn.execute("UPDATE users SET local_sections=? WHERE id=?", (_sections_value(sections), user_id))
    if is_admin is not None:
        conn.execute("UPDATE users SET is_admin=? WHERE id=?", (1 if is_admin else 0, user_id))
    if requests is not None:      # {"movies": bool, "tv": bool} (+ ev. "per_week": int, äldre klienter)
        conn.execute("UPDATE users SET req_movies=?, req_tv=? WHERE id=?",
                     (1 if requests.get("movies") else 0, 1 if requests.get("tv") else 0, user_id))
        if "per_week" in requests:
            conn.execute("UPDATE users SET req_week_limit=? WHERE id=?", (_limit_or_default(requests.get("per_week")), user_id))
    if disabled is not None:
        conn.execute("UPDATE users SET disabled=? WHERE id=?", (1 if disabled else 0, user_id))
        if disabled:
            conn.execute("DELETE FROM refresh_tokens WHERE user_id=?", (user_id,))


def _update_plex(conn, row, is_admin, acting_id, sections="keep", requests=None, site_perms=None):
    """Plex-konton: admin på sidan och egna behörigheter som bara gäller här.
    Utan egna behörigheter (site_perms=0) gäller bibliotek och önskningar enligt Plex och Seerr."""
    uid = row["id"]
    if is_admin is not None:
        if row["plex_owner"] and not is_admin:
            raise AccountError("Plex-serverns ägare är alltid administratör.")
        if acting_id == uid and not is_admin:
            raise AccountError("Du kan inte ta bort admin från ditt eget konto.")
        if not row["plex_owner"]:
            conn.execute("UPDATE users SET is_admin=?, admin_granted=? WHERE id=?",
                         (1 if is_admin else 0, 1 if is_admin else 0, uid))
    if site_perms is not None:
        conn.execute("UPDATE users SET site_perms=? WHERE id=?", (1 if site_perms else 0, uid))
    if sections != "keep":
        conn.execute("UPDATE users SET local_sections=? WHERE id=?", (_sections_value(sections), uid))
    if requests is not None:
        conn.execute("UPDATE users SET req_movies=?, req_tv=? WHERE id=?",
                     (1 if requests.get("movies") else 0, 1 if requests.get("tv") else 0, uid))
        if "per_week" in requests:
            conn.execute("UPDATE users SET req_week_limit=? WHERE id=?", (_limit_or_default(requests.get("per_week")), uid))


def site_perms(row):
    """Har Plex-kontot egna behörigheter på sidan (i stället för Plex)? E-postkonton har alltid det."""
    if not row:
        return False
    if is_local(row):
        return True
    return bool("site_perms" in row.keys() and row["site_perms"])


def plex_shared(user_id):
    """Biblioteken som Plex-kontot har fått delade i Plex."""
    return {r[0] for r in db.connect().execute("SELECT section_key FROM user_sections WHERE user_id=?", (user_id,))}


def change_own_password(user_row, current, new):
    """Användaren byter sitt eget lösenord (kräver nuvarande lösenord)."""
    if not is_local(user_row):
        raise AccountError("Plex-konton byter lösenord hos Plex.")
    if not check_password(current or "", user_row["password_hash"]):
        raise AccountError("Nuvarande lösenord stämmer inte.")
    if new == current:
        raise AccountError("Välj ett annat lösenord än det nuvarande.")
    problem = security.password_problem(new, user_row["username"], user_row["email"])
    if problem:
        raise AccountError(problem)
    conn = db.connect()
    conn.execute("UPDATE users SET password_hash=?, must_change_password=0 WHERE id=?",
                 (hash_password(new), user_row["id"]))
    conn.commit()


_USER_TABLES = ("refresh_tokens", "user_progress", "user_plex_watched", "user_subtitles", "ratings", "watched",
                "watchlist", "requests", "removed_requests", "request_shares", "auto_requests", "user_sections",
                "rec_hidden", "push_subs", "messages", "swipe_members", "swipe_votes", "mfa_challenges",
                "mfa_trusted", "game_scores", "fixer_history")


def delete(user_id, acting_id=None):
    if acting_id == user_id:
        raise AccountError("Du kan inte ta bort ditt eget konto.")
    conn = db.connect()
    row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if not row:
        raise AccountError("Kontot finns inte.")
    if not is_local(row) and row["plex_owner"]:
        raise AccountError("Plex-serverns ägare kan inte tas bort.")
    # Allt som hör till personen. Loggar och statistik (inloggningslogg, varningar, uppspelningar) sparas,
    # och id:n återanvänds aldrig (AUTOINCREMENT).
    try:
        for t in _USER_TABLES:
            try:
                conn.execute(f"DELETE FROM {t} WHERE user_id=?", (user_id,))
            except sqlite3.OperationalError as ex:
                if "no such table" not in str(ex):
                    raise
        conn.execute("UPDATE invites SET revoked=1 WHERE created_by=? AND used_at IS NULL", (user_id,))
        security.clear_sql(conn, row["email"])
        conn.execute("DELETE FROM users WHERE id=?", (user_id,))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise



def section_keys(row, all_keys):
    """Biblioteken ett e-postkonto får se (None i databasen = alla)."""
    if not row["local_sections"]:
        return list(all_keys)
    try:
        allowed = set(json.loads(row["local_sections"]))
    except ValueError:
        return list(all_keys)
    return [k for k in all_keys if k in allowed]


def section_of(meta):
    """Biblioteket en Plex-post hör till (från Plex, annars från den synkade biblioteksdatan)."""
    sec = str(meta.get("librarySectionID") or "")
    if sec:
        return sec
    keys = [str(k) for k in (meta.get("ratingKey"), meta.get("grandparentRatingKey"), meta.get("parentRatingKey")) if k]
    if not keys:
        return ""
    row = db.connect().execute("SELECT section_key FROM plex_items WHERE rating_key IN (%s) LIMIT 1"
                               % ",".join("?" * len(keys)), keys).fetchone()
    return str(row[0]) if row else ""


def list_users():
    conn = db.connect()
    locks = security.locked_accounts()
    now = int(time.time())
    sessions = {r[0]: r[1] for r in conn.execute(
        "SELECT user_id, COUNT(DISTINCT sid) FROM refresh_tokens WHERE expires>=? GROUP BY user_id", (now,))}
    rows = conn.execute("SELECT * FROM users ORDER BY auth='local', lower(username)").fetchall()
    out = []
    shared = {}
    for k, v in conn.execute("SELECT user_id, section_key FROM user_sections"):
        shared.setdefault(k, []).append(v)
    for r in rows:
        local = is_local(r)
        own = site_perms(r)
        secs = None
        if own and r["local_sections"]:
            try:
                secs = json.loads(r["local_sections"])
            except ValueError:
                secs = None
        out.append({"id": r["id"], "name": r["username"], "email": r["email"], "type": "local" if local else "plex",
                    "plex_owner": bool(r["plex_owner"]) if not local else False,
                    "is_admin": bool(r["is_admin"]), "disabled": bool(r["disabled"]), "sections": secs,
                    "blocked": bool(r["blocked"]), "plex_missing": bool(r["plex_missing"]) if not local else False, "blocked_at": r["blocked_at"], "blocked_reason": r["blocked_reason"],
                    "created_at": r["created_at"], "last_login": r["last_login"],
                    "locked_until": locks.get((r["email"] or "").lower()) if local else None,
                    "must_change_password": bool(r["must_change_password"]) if local else False,
                    "sessions": sessions.get(r["id"], 0),
                    "site_perms": own, "plex_sections": None if local else sorted(shared.get(r["id"], [])),
                    "signed_in_ever": bool(r["last_login"]),
                    "tour_pending": not r["tour_seen"],
                    "news_email": bool(r["news_email"]) if "news_email" in r.keys() else False,
                    "news_push": bool(r["news_push"]) if "news_push" in r.keys() else False,
                    "torrent": bool(r["torrent"]) if "torrent" in r.keys() else False,
                    "plex_coll": bool(r["plex_coll"]) if "plex_coll" in r.keys() else False,
                    "requests": {"movies": bool(r["req_movies"]), "tv": bool(r["req_tv"]),
                                 "per_week": effective_limit(r), "own_limit": r["req_week_limit"],
                                 **quota(r)}})
    return out


# ---------- Tittarhistorik för e-postkonton ----------

def progress(user_id, rating_key):
    return db.connect().execute("SELECT * FROM user_progress WHERE user_id=? AND rating_key=?",
                                (user_id, str(rating_key))).fetchone()


def save_progress(user_id, meta_info, time_ms, finished):
    """Sparar var e-postkontot är i filmen/avsnittet; markerar som sett nära slutet."""
    rk, dur = str(meta_info["rating_key"]), int(meta_info.get("duration") or 0)
    watched = 1 if finished or (dur and time_ms >= dur * 0.9) else 0
    offset = 0 if watched else int(time_ms)
    conn = db.connect()
    prev = progress(user_id, rk)
    if prev and prev["watched"] and not watched and offset < 60000:
        watched = 1                                        # öppnade en sedd film igen och stängde direkt
    if watched and not (prev and prev["watched"]):
        from . import stats
        stats.record_local_watched(conn, user_id, rk, meta_info)
    conn.execute("""INSERT INTO user_progress (user_id, rating_key, show_key, season_key, offset_ms, duration, watched,
                    updated_at) VALUES (?,?,?,?,?,?,?,?)
                    ON CONFLICT(user_id, rating_key) DO UPDATE SET offset_ms=excluded.offset_ms,
                    duration=excluded.duration, watched=MAX(user_progress.watched, excluded.watched),
                    updated_at=excluded.updated_at""",
                 (user_id, rk, meta_info.get("show_key"), meta_info.get("season_key"), offset, dur, watched,
                  int(time.time())))
    if watched:
        show = meta_info.get("show_key")
        if show:
            viewed = conn.execute("SELECT COUNT(*) FROM user_progress WHERE user_id=? AND show_key=? AND watched=1",
                                  (user_id, show)).fetchone()[0]
            total = meta_info.get("show_total") or viewed
            conn.execute("""INSERT INTO user_plex_watched (user_id, rating_key, viewed, total) VALUES (?,?,?,?)
                            ON CONFLICT(user_id, rating_key) DO UPDATE SET viewed=excluded.viewed, total=excluded.total""",
                         (user_id, show, viewed, total))
            key = show
        else:
            conn.execute("""INSERT INTO user_plex_watched (user_id, rating_key, viewed, total) VALUES (?,?,1,1)
                            ON CONFLICT(user_id, rating_key) DO UPDATE SET viewed=1, total=1""", (user_id, rk))
            key = rk
        lid = conn.execute("SELECT tmdb_id FROM plex_items WHERE rating_key=?", (key,)).fetchone()
        if lid and lid[0] and (not show or viewed >= total):
            conn.execute("INSERT OR IGNORE INTO watched (user_id, movie_id, source) VALUES (?,?,'plex')",
                         (user_id, lid[0]))
    conn.commit()


def overlay(user_id, meta):
    """Byter Plex sett-status (serverns konto) mot e-postkontots egen historik i en Plex-post."""
    if not meta:
        return meta
    conn = db.connect()
    rk, kind = str(meta.get("ratingKey")), meta.get("type")
    if kind in ("movie", "episode"):
        p = progress(user_id, rk)
        meta["viewCount"] = 1 if p and p["watched"] else 0
        meta["viewOffset"] = p["offset_ms"] if p and not p["watched"] and p["offset_ms"] else None
        if not meta["viewOffset"]:
            meta.pop("viewOffset", None)
    elif kind in ("show", "season"):
        col = "show_key" if kind == "show" else "season_key"
        meta["viewedLeafCount"] = conn.execute(
            f"SELECT COUNT(*) FROM user_progress WHERE user_id=? AND {col}=? AND watched=1", (user_id, rk)).fetchone()[0]
    return meta


# ---------- Önskningar för e-postkonton (via Radarr/Sonarr) ----------

WEEK = 7 * 24 * 3600


def can_torrent(user_row):
    """Får kontot se menyn Nytt (torrentflödet)? Administratörer får alltid."""
    if not user_row:
        return False
    return bool(user_row["is_admin"] or ("torrent" in user_row.keys() and user_row["torrent"]))


def set_torrent(user_id, on):
    conn = db.connect()
    conn.execute("UPDATE users SET torrent=? WHERE id=?", (1 if on else 0, user_id))
    conn.commit()


def can_request(user_row, media):
    """Får kontot önska den här typen (movie/tv)? Administratörer får alltid."""
    if user_row["is_admin"] or not site_perms(user_row):
        return True               # Plex-konto utan egna behörigheter: Plex och Seerr bestämmer
    return bool(user_row["req_tv"] if media == "tv" else user_row["req_movies"])


def quota(user_row):
    """Gräns per 7 dagar: {limit, used, left, next_free} (limit 0 = obegränsat, administratörer har ingen gräns).
    Egen gräns för kontot, annars standardgränsen. Gäller alla konton, även Plex-konton som önskar via Seerr."""
    limit = effective_limit(user_row)
    rows = db.connect().execute(
        "SELECT t FROM (SELECT CAST(strftime('%s', created_at) AS INTEGER) t, created_at FROM requests WHERE user_id=? "
        "AND status != 'failed' UNION ALL SELECT CAST(strftime('%s', created_at) AS INTEGER) t, created_at "
        "FROM removed_requests WHERE user_id=?) WHERE created_at >= datetime('now', '-7 days') ORDER BY t",
        (user_row["id"], user_row["id"])).fetchall()
    used = len(rows)
    if not limit:
        return {"limit": 0, "used": used, "left": None, "next_free": None}
    left = max(0, limit - used)
    next_free = (rows[used - limit]["t"] + WEEK) if left == 0 and rows else None
    return {"limit": limit, "used": used, "left": left, "next_free": next_free}
