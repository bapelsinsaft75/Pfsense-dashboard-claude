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
import time

from . import db

MIN_PASSWORD = 8
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_DUMMY = None


class AccountError(ValueError):
    pass


def is_local(row):
    return bool(row) and (row["auth"] or "plex") == "local"


# ---------- Lösenord (scrypt, salt per konto) ----------

def hash_password(pw):
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${h.hex()}"


def check_password(pw, stored):
    try:
        kind, salt, h = (stored or "").split("$")
        if kind != "scrypt":
            return False
        calc = hashlib.scrypt((pw or "").encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1, dklen=32)
        return hmac.compare_digest(calc.hex(), h)
    except (ValueError, TypeError):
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
        if len(password or "") < MIN_PASSWORD:
            raise AccountError(f"Lösenordet måste vara minst {MIN_PASSWORD} tecken.")
        if len(password) > 200:
            raise AccountError("Lösenordet är för långt.")
    clash = db.connect().execute("SELECT id FROM users WHERE lower(email)=? AND id IS NOT ?", (email, user_id)).fetchone()
    if clash:
        raise AccountError("Det finns redan ett konto med den e-postadressen.")
    return name, email


def _sections_value(sections):
    if sections is None:
        return None                                      # alla bibliotek
    keys = [str(k) for k in sections if str(k).isdigit()]
    return json.dumps(keys)


def create(admin_id, name, email, password, sections=None, is_admin=False):
    name, email = _validate(name, email, password)
    conn = db.connect()
    cur = conn.execute("""INSERT INTO users (username, email, is_admin, auth, password_hash, local_sections,
                          created_by, verified_at) VALUES (?,?,?,'local',?,?,?,?)""",
                       (name, email, 1 if is_admin else 0, hash_password(password), _sections_value(sections),
                        admin_id, int(time.time())))
    conn.commit()
    return cur.lastrowid


def update(user_id, name=None, email=None, password=None, sections="keep", disabled=None, is_admin=None, acting_id=None):
    conn = db.connect()
    row = conn.execute("SELECT * FROM users WHERE id=? AND auth='local'", (user_id,)).fetchone()
    if not row:
        raise AccountError("Kontot finns inte.")
    name, email = _validate(name if name is not None else row["username"],
                            email if email is not None else row["email"], password, user_id, need_password=False)
    conn.execute("UPDATE users SET username=?, email=? WHERE id=?", (name, email, user_id))
    if password:
        conn.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(password), user_id))
        conn.execute("DELETE FROM refresh_tokens WHERE user_id=?", (user_id,))     # logga ut överallt
    if sections != "keep":
        conn.execute("UPDATE users SET local_sections=? WHERE id=?", (_sections_value(sections), user_id))
    if acting_id == user_id and (disabled or is_admin is False):
        raise AccountError("Du kan inte stänga av eller ta bort admin från ditt eget konto.")
    if is_admin is not None:
        conn.execute("UPDATE users SET is_admin=? WHERE id=?", (1 if is_admin else 0, user_id))
    if disabled is not None:
        conn.execute("UPDATE users SET disabled=? WHERE id=?", (1 if disabled else 0, user_id))
        if disabled:
            conn.execute("DELETE FROM refresh_tokens WHERE user_id=?", (user_id,))
    conn.commit()


def delete(user_id, acting_id=None):
    if acting_id == user_id:
        raise AccountError("Du kan inte ta bort ditt eget konto.")
    conn = db.connect()
    if not conn.execute("SELECT 1 FROM users WHERE id=? AND auth='local'", (user_id,)).fetchone():
        raise AccountError("Kontot finns inte.")
    for t in ("refresh_tokens", "user_progress", "user_plex_watched", "user_subtitles", "ratings", "watched", "requests"):
        conn.execute(f"DELETE FROM {t} WHERE user_id=?", (user_id,))
    conn.execute("DELETE FROM users WHERE id=?", (user_id,))
    conn.commit()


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
    rows = conn.execute("SELECT * FROM users ORDER BY auth='local', lower(username)").fetchall()
    out = []
    for r in rows:
        local = is_local(r)
        secs = None
        if local and r["local_sections"]:
            try:
                secs = json.loads(r["local_sections"])
            except ValueError:
                secs = None
        out.append({"id": r["id"], "name": r["username"], "email": r["email"], "type": "local" if local else "plex",
                    "is_admin": bool(r["is_admin"]), "disabled": bool(r["disabled"]), "sections": secs,
                    "created_at": r["created_at"], "last_login": r["last_login"]})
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
