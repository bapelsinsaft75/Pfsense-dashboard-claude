"""Enkla JWT-tokens (HS256) för inloggning. Konton skapas bara via Plex."""
import base64
import hashlib
import hmac
import json
import secrets
import sqlite3
import time

from . import blocklist, config, db

ACCESS_TTL = 60 * 60                  # 1 timme
REFRESH_TTL = 60 * 60 * 24 * 30       # "Kom ihåg mig": en inloggning gäller högst 30 dagar
IDLE_TTL = 60 * 60 * 24 * 30          # ... även om den inte används
SHORT_TTL = 60 * 60 * 24              # utan "Kom ihåg mig": högst ett dygn
SHORT_IDLE = 60 * 60 * 12             # ... och upphör efter 12 timmar utan användning


def idle_for(remember):
    return IDLE_TTL if remember is None or remember else SHORT_IDLE


_IDLE_SQL = f"(CASE WHEN COALESCE(remember,1)=1 THEN {IDLE_TTL} ELSE {SHORT_IDLE} END)"
ROTATE_GRACE = 60                     # sekunder som en utbytt refresh-token fortfarande gäller
TOUCH_EVERY = 300                     # uppdatera "senast använd" högst var 5:e minut


def _b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _sign(msg):
    return hmac.new(config.secret_key().encode(), msg.encode(), hashlib.sha256).digest()


def make_access(user_id, sid):
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    now = int(time.time())
    payload = _b64(json.dumps({"sub": str(user_id), "sid": sid, "iat": now, "exp": now + ACCESS_TTL}).encode())
    return f"{header}.{payload}.{_b64(_sign(f'{header}.{payload}'))}"


def verify_access(token):
    """(användar-id, sessions-id) för en giltig åtkomsttoken, annars (None, None)."""
    try:
        header, payload, sig = token.split(".")
        if not hmac.compare_digest(_sign(f"{header}.{payload}"), _unb64(sig)):
            return None, None
        data = json.loads(_unb64(payload))
        if int(data["exp"]) < time.time():
            return None, None
        return int(data["sub"]), data.get("sid")
    except (ValueError, KeyError, TypeError):
        return None, None


# ---------- Sessioner (en per inloggad enhet) ----------

def _client_info(request):
    if request is None:
        return None, None
    ip = request.client.host if request.client else None
    return ip, (request.headers.get("user-agent") or "")[:300]


def session_alive(user_id, sid, touch=True):
    """Finns sessionen kvar (inte utloggad, inte för gammal, inte inaktiv för länge)?"""
    if not sid:
        return False
    now = int(time.time())
    conn = db.connect()
    row = conn.execute("""SELECT MAX(expires) exp, MAX(last_used) last, MIN(COALESCE(remember,1)) rem
                          FROM refresh_tokens WHERE sid=? AND user_id=?""", (sid, user_id)).fetchone()
    if not row or not row["exp"] or row["exp"] < now or (row["last"] or 0) < now - idle_for(row["rem"]):
        return False
    if touch and (row["last"] or 0) < now - TOUCH_EVERY and not conn.in_transaction:
        # Bara ett "senast använd"-värde: om databasen är låst (t.ex. av Plex-synken) hoppas det över i stället
        # för att låta besökaren vänta – det uppdateras vid ett senare anrop
        conn.execute("PRAGMA busy_timeout=200")
        try:
            conn.execute("UPDATE refresh_tokens SET last_used=? WHERE sid=?", (now, sid))
            conn.commit()
        except sqlite3.OperationalError:
            conn.rollback()
        finally:
            conn.execute("PRAGMA busy_timeout=30000")
    return True


def issue_tokens(user_id, request=None, sid=None, remember=True):
    """Ny inloggning (ny session) eller nya tokens för en befintlig session (samma sid).
    remember: "Kom ihåg mig i 30 dagar" – annars gäller inloggningen ett dygn (12 timmar utan användning).
    En befintlig session behåller sitt val."""
    conn = db.connect()
    now = int(time.time())
    ip, ua = _client_info(request)
    created = now
    if sid:
        old = conn.execute("SELECT MIN(created_at) c, MIN(COALESCE(remember,1)) rem FROM refresh_tokens WHERE sid=? AND user_id=?",
                           (sid, user_id)).fetchone()
        created = (old["c"] if old and old["c"] else now)
        if old and old["rem"] is not None:
            remember = bool(old["rem"])
        # De gamla tokens för sessionen gäller en minut till: flera flikar som förnyar samtidigt ska inte
        # logga ut varandra. Utloggning tar ändå bort alla direkt (revoke).
        conn.execute("UPDATE refresh_tokens SET expires=MIN(expires, ?) WHERE sid=?", (now + ROTATE_GRACE, sid))
    else:
        sid = secrets.token_urlsafe(12)
    refresh = secrets.token_urlsafe(40)
    conn.execute("""INSERT INTO refresh_tokens(token, user_id, expires, sid, created_at, last_used, ip, user_agent, remember)
                    VALUES (?,?,?,?,?,?,?,?,?)""", (refresh, user_id, created + (REFRESH_TTL if remember else SHORT_TTL),
                                                   sid, created, now, ip, ua, 1 if remember else 0))
    conn.execute(f"DELETE FROM refresh_tokens WHERE expires < ? OR COALESCE(last_used, 0) < ? - {_IDLE_SQL}", (now, now))
    conn.commit()
    return {"access_token": make_access(user_id, sid), "refresh_token": refresh, "token_type": "bearer",
            "session_id": sid}


def refresh(token, request=None):
    conn = db.connect()
    row = conn.execute("SELECT * FROM refresh_tokens WHERE token=?", (token,)).fetchone()
    now = int(time.time())
    if not row or row["expires"] < now or (row["last_used"] or now) < now - idle_for(row["remember"]) \
            or not _active_user(row["user_id"]):
        if row:
            conn.execute("DELETE FROM refresh_tokens WHERE token=?", (token,))
            conn.commit()
        return None
    return issue_tokens(row["user_id"], request, sid=row["sid"] or None)


def revoke(token):
    conn = db.connect()
    row = conn.execute("SELECT sid FROM refresh_tokens WHERE token=?", (token,)).fetchone()
    if row and row["sid"]:
        conn.execute("DELETE FROM refresh_tokens WHERE sid=?", (row["sid"],))
    conn.execute("DELETE FROM refresh_tokens WHERE token=?", (token,))
    conn.commit()


def list_sessions(user_id):
    now = int(time.time())
    rows = db.connect().execute("""SELECT sid, MIN(created_at) created_at, MAX(last_used) last_used, ip, user_agent
            FROM refresh_tokens WHERE user_id=? AND expires>=? AND COALESCE(last_used,0)>=? - {_IDLE_SQL} AND sid IS NOT NULL
            GROUP BY sid ORDER BY last_used DESC""".format(_IDLE_SQL=_IDLE_SQL), (user_id, now, now)).fetchall()
    return [dict(r) for r in rows]


def revoke_session(user_id, sid):
    conn = db.connect()
    cur = conn.execute("DELETE FROM refresh_tokens WHERE user_id=? AND sid=?", (user_id, sid))
    conn.commit()
    return cur.rowcount > 0


def revoke_all(user_id, keep_sid=None):
    conn = db.connect()
    if keep_sid:
        conn.execute("DELETE FROM refresh_tokens WHERE user_id=? AND sid IS NOT ?", (user_id, keep_sid))
    else:
        conn.execute("DELETE FROM refresh_tokens WHERE user_id=?", (user_id,))
    conn.commit()


# ---------- Sessionscookie (läses av servern, även för bilder och sidladdningar) ----------
SESSION_COOKIE = "fd_sess"
SEEN = {}       # sessions-id -> (senaste anrop, sökväg) – i minnet, för "Aktiva just nu"
SESSION_TTL = REFRESH_TTL


def make_session(user_id, sid):
    exp = int(time.time()) + SESSION_TTL
    msg = f"{user_id}.{sid}.{exp}"
    return f"{msg}.{_b64(_sign('sess:' + msg))}"


def verify_session(value):
    """(användar-id, sessions-id) för en giltig sessionscookie, annars (None, None)."""
    try:
        uid, sid, exp, sig = (value or "").split(".")
        msg = f"{uid}.{sid}.{exp}"
        if not hmac.compare_digest(_sign("sess:" + msg), _unb64(sig)) or int(exp) < time.time():
            return None, None
        return int(uid), sid
    except (ValueError, TypeError):
        return None, None


def cookie_secure(request):
    """Ska cookien bara skickas över https? Ja när anropet kom via https (uvicorn räknar X-Forwarded-Proto bara
    från TRUSTED_PROXIES), men också när sidan nås på PUBLIC_URL:s adress och den är https – då skyddas cookien
    även om TRUSTED_PROXIES saknas eller är fel inställt."""
    if request.url.scheme == "https":
        return True
    pub = config.PUBLIC_URL.lower()
    if pub.startswith("https://"):
        host = pub[8:].split("/", 1)[0].split(":", 1)[0]
        return (request.url.hostname or "").lower() == host
    return False


def set_session_cookie(response, request, user_id, sid):
    secure = cookie_secure(request)
    # Utan "Kom ihåg mig" blir cookien en sessionscookie (försvinner när webbläsaren stängs)
    row = db.connect().execute("SELECT MIN(COALESCE(remember,1)) rem FROM refresh_tokens WHERE sid=?", (sid,)).fetchone() \
        if sid else None
    remember = not row or row["rem"] is None or bool(row["rem"])
    response.set_cookie(SESSION_COOKIE, make_session(user_id, sid), max_age=SESSION_TTL if remember else None,
                        httponly=True, samesite="lax", secure=secure, path="/")


def clear_session_cookie(response):
    response.delete_cookie(SESSION_COOKIE, path="/")


def _active_user(uid):
    if not uid:
        return None
    row = db.connect().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if not row or ("disabled" in row.keys() and row["disabled"]) or ("blocked" in row.keys() and row["blocked"]):
        return None
    if row["email"] and blocklist.check_email(row["email"]):
        return None
    return row


def user_from_request(request):
    """Inloggad användare via Bearer-token eller sessionscookie, om sessionen fortfarande finns.
    Spärrade användare och utloggade sessioner räknas som utloggade. Sessionens id sparas i request.state.sid."""
    h = request.headers.get("authorization", "")
    if h.lower().startswith("bearer "):
        uid, sid = verify_access(h[7:].strip())
        if uid and session_alive(uid, sid):
            user = _active_user(uid)
            if user:
                request.state.sid = sid
                _seen(request, sid)
                return user
    uid, sid = verify_session(request.cookies.get(SESSION_COOKIE))
    if uid and session_alive(uid, sid):
        user = _active_user(uid)
        if user:
            request.state.sid = sid
            _seen(request, sid)
            return user
    return None


def _seen(request, sid):
    """Senaste aktivitet och vilken sida användaren är på (sidladdning, eller Referer för API-anrop)."""
    path = request.url.path
    page = None
    if "text/html" in request.headers.get("accept", ""):
        page = path
    elif path.startswith("/api/"):
        ref = request.headers.get("referer") or ""
        if "://" in ref:
            page = "/" + ref.split("://", 1)[1].partition("/")[2].split("?")[0].split("#")[0]
    old = SEEN.get(sid)
    now = int(time.time())
    SEEN[sid] = (now, page or (old[1] if old else None))
    if len(SEEN) > 2000:
        # Glöm sessioner som inte hörts av på ett dygn (listan växer annars för evigt)
        for k in [k for k, v in SEEN.items() if now - v[0] > 86400]:
            SEEN.pop(k, None)


def current_sid(request):
    return getattr(request.state, "sid", None)


def revoke_user(user_id):
    """Spärrar en användare (t.ex. när Plex-åtkomsten till servern tagits bort)."""
    conn = db.connect()
    conn.execute("UPDATE users SET disabled=1 WHERE id=?", (user_id,))
    conn.execute("DELETE FROM refresh_tokens WHERE user_id=?", (user_id,))
    conn.commit()


def user_json(row):
    from . import accounts
    if not row:
        return None
    conn = db.connect()
    rated = conn.execute("SELECT COUNT(*) FROM ratings WHERE user_id=?", (row["id"],)).fetchone()[0]
    watched = conn.execute("SELECT COUNT(*) FROM watched WHERE user_id=?", (row["id"],)).fetchone()[0]
    return {
        "id": row["id"],
        "user_id": row["id"],
        "username": row["username"],
        "display_name": row["username"],
        "email": row["email"],
        "avatar_url": row["thumb"],
        "is_active": True,
        "is_verified": True,
        "email_verified": True,
        "is_superuser": bool(row["is_admin"]),
        "is_admin": bool(row["is_admin"]),
        "created_at": row["created_at"],
        "rated_count": rated,
        "watched_count": watched,
        "auth_provider": "local" if (row["auth"] or "plex") == "local" else "plex",
        "must_change_password": bool(row["must_change_password"]) if "must_change_password" in row.keys() else False,
        "can_request_movies": accounts.can_request(row, "movie"),
        "can_request_tv": accounts.can_request(row, "tv"),
        "site_perms": accounts.site_perms(row),
        "can_torrent": accounts.can_torrent(row),
        "can_plex_coll": bool(row["is_admin"] or ("plex_coll" in row.keys() and row["plex_coll"])),
        "has_password": (row["auth"] or "plex") == "local",
        "tour_seen": bool(row["tour_seen"]) if "tour_seen" in row.keys() else True,
    }
