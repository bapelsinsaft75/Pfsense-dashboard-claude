"""Tvåstegsverifiering för e-postkonton: en 6-siffrig kod skickas till kontots e-postadress vid inloggning.
Plex-konton hanterar sin egen tvåstegsverifiering hos Plex.

Läge (meta mfa_mode): off = av, optional = varje person väljer själv, required = krävs för alla e-postkonton.
En betrodd enhet (kryssrutan "Kom ihåg den här enheten") slipper koden i 30 dagar."""
import hashlib
import hmac
import html
import logging
import secrets
import time

from . import db, mailer

log = logging.getLogger("filmdilemma.mfa")

CODE_TTL = 10 * 60
MAX_TRIES = 5
MAX_SENDS = 5
RESEND_WAIT = 30
TRUST_DAYS = 30
TRUST_COOKIE = "fd_mfa_trust"
MODES = ("off", "optional", "required")


def _h(s):
    return hashlib.sha256((s or "").encode()).hexdigest()


def mode():
    m = db.get_meta("mfa_mode") or "optional"
    return m if m in MODES else "optional"


def set_mode(m):
    if m not in MODES:
        raise ValueError("Okänt läge")
    db.set_meta("mfa_mode", m)


def user_enabled(u):
    """Kräver kontot kod (oavsett om e-post går att skicka)?"""
    if (u["auth"] or "plex") != "local" or not u["email"]:
        return False
    m = mode()
    if m == "required":
        return True
    if m == "optional":
        return bool(u["mfa_email"]) if "mfa_email" in u.keys() else False
    return False


def needed(u):
    """Ska koden krävas vid den här inloggningen? Gäller även när e-post inte är inställd – då stoppas
    inloggningen hellre än att koden hoppas över utan att någon märker det."""
    return user_enabled(u)


def mask(email):
    name, _, dom = (email or "").partition("@")
    if not dom:
        return "din e-post"
    vis = name[:2] if len(name) > 3 else name[:1]
    return f"{vis}{'•' * max(2, len(name) - len(vis))}@{dom}"


def _code():
    return f"{secrets.randbelow(1_000_000):06d}"


def _email(code, name):
    text = (f"Hej {name}!\n\nDin inloggningskod till Filmkväll är: {code}\n\n"
            f"Koden gäller i {CODE_TTL // 60} minuter. Har du inte försökt logga in? Byt lösenord – "
            "någon kan känna till ditt nuvarande.\n")
    e = html.escape
    body = f"""<!doctype html><html><body style="margin:0;background:#0d0d10;font-family:Helvetica,Arial,sans-serif;color:#f2efe8">
<div style="max-width:480px;margin:0 auto;padding:32px 24px">
<p style="font-size:20px;font-weight:700;color:#f5c400;margin:0 0 18px">🎬 Filmkväll</p>
<p style="font-size:16px;margin:0 0 14px">Hej {e(name)}!</p>
<p style="font-size:15px;line-height:1.5;margin:0 0 18px;color:#d6d2ca">Din inloggningskod:</p>
<p style="font-size:34px;letter-spacing:8px;font-weight:700;margin:0 0 22px;color:#f5c400;font-family:Menlo,Consolas,monospace">{e(code)}</p>
<p style="font-size:13px;line-height:1.5;color:#8d8a83;margin:0">Koden gäller i {CODE_TTL // 60} minuter. Har du inte försökt logga in? Byt lösenord – någon kan känna till ditt nuvarande.</p>
</div></body></html>"""
    return f"{code} är din kod till Filmkväll", text, body


async def start(u, remember=True):
    """Skapar en utmaning och mejlar koden. Returnerar utmaningens id."""
    cid = secrets.token_urlsafe(24)
    code = _code()
    now = int(time.time())
    conn = db.connect()
    conn.execute("DELETE FROM mfa_challenges WHERE expires_at < ? OR user_id=?", (now - 3600, u["id"]))
    conn.execute("""INSERT INTO mfa_challenges(id_hash, user_id, code_hash, created_at, expires_at, tries, sends, last_sent, remember)
                    VALUES(?,?,?,?,?,0,1,?,?)""", (_h(cid), u["id"], _h(code), now, now + CODE_TTL, now, 1 if remember else 0))
    conn.commit()
    subject, text, body = _email(code, u["username"] or "")
    await mailer.send(u["email"], subject, text, body)
    return cid


def challenge_user(cid):
    """Kontot som en utmaning gäller (för att räkna felaktiga koder mot kontots spärr)."""
    c = _get(cid) if cid else None
    return c["user_id"] if c else None


def _get(cid):
    return db.connect().execute("SELECT * FROM mfa_challenges WHERE id_hash=?", (_h(cid),)).fetchone()


async def resend(cid):
    """Ny kod till samma utmaning. Returnerar (ok, felmeddelande)."""
    c = _get(cid)
    now = int(time.time())
    if not c or c["used"]:
        return False, "Inloggningen har gått ut. Börja om."
    if c["tries"] >= MAX_TRIES:
        return False, "För många felaktiga koder. Börja om med lösenordet."
    if c["sends"] >= MAX_SENDS:
        return False, "Du har fått för många koder. Börja om med lösenordet."
    if now - (c["last_sent"] or 0) < RESEND_WAIT:
        return False, f"Vänta {RESEND_WAIT - (now - (c['last_sent'] or 0))} sekunder innan du ber om en ny kod."
    u = db.connect().execute("SELECT * FROM users WHERE id=?", (c["user_id"],)).fetchone()
    if not u:
        return False, "Inloggningen har gått ut. Börja om."
    code = _code()
    conn = db.connect()
    conn.execute("""UPDATE mfa_challenges SET code_hash=?, expires_at=?, sends=sends+1, last_sent=?
                    WHERE id_hash=?""", (_h(code), now + CODE_TTL, now, _h(cid)))
    conn.commit()
    subject, text, body = _email(code, u["username"] or "")
    await mailer.send(u["email"], subject, text, body)
    return True, None


def verify(cid, code):
    """Returnerar (användar-id, None, kom-ihåg-mig) vid rätt kod, annars (None, felmeddelande, None)."""
    c = _get(cid)
    now = int(time.time())
    if not c or c["used"] or c["expires_at"] < now:
        return None, "Koden har gått ut. Be om en ny kod eller börja om.", None
    if c["tries"] >= MAX_TRIES:
        return None, "För många felaktiga koder. Börja om med lösenordet.", None
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    conn = db.connect()
    if len(code) != 6 or not hmac.compare_digest(_h(code), c["code_hash"]):
        conn.execute("UPDATE mfa_challenges SET tries=tries+1 WHERE id_hash=?", (_h(cid),))
        conn.commit()
        left = MAX_TRIES - c["tries"] - 1
        return None, ("Fel kod." + (f" {left} försök kvar." if left > 0 else " Börja om med lösenordet.")), None
    conn.execute("UPDATE mfa_challenges SET used=1 WHERE id_hash=?", (_h(cid),))
    conn.commit()
    return c["user_id"], None, bool(c["remember"]) if "remember" in c.keys() and c["remember"] is not None else True


# ---------- Betrodda enheter ----------

def trust(user_id):
    tok = secrets.token_urlsafe(32)
    now = int(time.time())
    conn = db.connect()
    conn.execute("DELETE FROM mfa_trusted WHERE expires_at < ?", (now,))
    conn.execute("INSERT INTO mfa_trusted(token_hash, user_id, created_at, expires_at) VALUES(?,?,?,?)",
                 (_h(tok), user_id, now, now + TRUST_DAYS * 86400))
    conn.commit()
    return tok


def trusted(request, user_id):
    tok = request.cookies.get(TRUST_COOKIE)
    if not tok:
        return False
    return bool(db.connect().execute("SELECT 1 FROM mfa_trusted WHERE token_hash=? AND user_id=? AND expires_at > ?",
                                     (_h(tok), user_id, int(time.time()))).fetchone())


def forget(user_id):
    """Glöm alla betrodda enheter (lösenordsbyte, utloggning överallt, avstängd tvåstegsverifiering)."""
    conn = db.connect()
    conn.execute("DELETE FROM mfa_trusted WHERE user_id=?", (user_id,))
    conn.commit()


def set_user(user_id, on):
    conn = db.connect()
    conn.execute("UPDATE users SET mfa_email=? WHERE id=?", (1 if on else 0, user_id))
    conn.commit()
    forget(user_id)


def stats():
    conn = db.connect()
    local = conn.execute("SELECT COUNT(*) FROM users WHERE auth='local'").fetchone()[0]
    on = conn.execute("SELECT COUNT(*) FROM users WHERE auth='local' AND COALESCE(mfa_email,0)=1").fetchone()[0]
    return {"local": local, "on": on}
