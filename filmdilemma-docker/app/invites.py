"""Inbjudningslänkar: admin skapar en länk (och skickar den med e-post om man vill), mottagaren väljer lösenord."""
import hashlib
import html
import json
import secrets
import time

from . import accounts, config, db, mailer


class InviteError(Exception):
    pass


def _hash(token):
    return hashlib.sha256((token or "").encode()).hexdigest()


def link(token):
    return f"{config.PUBLIC_URL}/inbjudan/{token}"


def create(admin_id, name="", email="", days=7, sections=None, movies=False, tv=False, per_week=None):
    email = (email or "").strip().lower()
    name = " ".join((name or "").split())[:60]
    if email:
        if not accounts._EMAIL.match(email):
            raise InviteError("Ogiltig e-postadress.")
        if db.connect().execute("SELECT 1 FROM users WHERE lower(email)=?", (email,)).fetchone():
            raise InviteError("Det finns redan ett konto med den e-postadressen.")
    days = max(1, min(60, int(days or 7)))
    token = secrets.token_urlsafe(24)
    perms = {"sections": [str(k) for k in sections] if sections is not None else None,
             "movies": 1 if movies else 0, "tv": 1 if tv else 0, "per_week": accounts._limit_or_default(per_week)}
    now = int(time.time())
    conn = db.connect()
    cur = conn.execute("""INSERT INTO invites(token_hash, created_by, created_at, expires_at, name, email, perms)
                          VALUES (?,?,?,?,?,?,?)""", (_hash(token), admin_id, now, now + days * 86400, name or None,
                                                       email or None, json.dumps(perms)))
    conn.commit()
    return cur.lastrowid, token


def _status(r, now=None):
    now = now or time.time()
    if r["used_at"]:
        return "used"
    if r["revoked"]:
        return "revoked"
    if r["expires_at"] < now:
        return "expired"
    return "active"


def list_all():
    rows = db.connect().execute("""SELECT i.*, u.username used_name FROM invites i LEFT JOIN users u ON u.id=i.used_by
                                   ORDER BY i.created_at DESC LIMIT 100""").fetchall()
    out = []
    for r in rows:
        p = json.loads(r["perms"] or "{}")
        out.append({"id": r["id"], "name": r["name"], "email": r["email"], "created_at": r["created_at"],
                    "expires_at": r["expires_at"], "sent_at": r["sent_at"], "used_at": r["used_at"],
                    "used_name": r["used_name"], "status": _status(r), "perms": p})
    return out


def revoke(iid):
    conn = db.connect()
    n = conn.execute("UPDATE invites SET revoked=1 WHERE id=? AND used_at IS NULL", (iid,)).rowcount
    conn.commit()
    return n > 0


def lookup(token):
    r = db.connect().execute("SELECT * FROM invites WHERE token_hash=?", (_hash(token),)).fetchone()
    if not r or _status(r) != "active":
        return None
    return r


def accept(token, name, email, password):
    r = lookup(token)
    if not r:
        raise InviteError("Inbjudan är inte giltig längre. Be om en ny länk.")
    if r["email"]:
        email = r["email"]
    p = json.loads(r["perms"] or "{}")
    conn = db.connect()
    # Lägg beslag på inbjudan först (i ett enda steg), så att två samtidiga anrop med samma länk inte kan
    # skapa två konton
    claimed = conn.execute("UPDATE invites SET used_at=? WHERE id=? AND used_at IS NULL AND COALESCE(revoked,0)=0 AND expires_at>=?",
                           (int(time.time()), r["id"], int(time.time()))).rowcount
    conn.commit()
    if not claimed:
        raise InviteError("Inbjudan är inte giltig längre. Be om en ny länk.")
    try:
        uid = accounts.create(r["created_by"], name, email, password, p.get("sections"), False,
                              bool(p.get("movies")), bool(p.get("tv")), p.get("per_week"))
    except BaseException as ex:
        conn.rollback()
        conn.execute("UPDATE invites SET used_at=NULL WHERE id=?", (r["id"],))   # lämna tillbaka inbjudan
        conn.commit()
        if isinstance(ex, accounts.AccountError):
            raise InviteError(str(ex)) from ex
        raise
    # Lösenordet valde personen själv – inget byte vid första inloggningen
    conn.execute("UPDATE users SET must_change_password=0 WHERE id=?", (uid,))
    conn.execute("UPDATE invites SET used_by=? WHERE id=?", (uid, r["id"]))
    conn.commit()
    return uid


def email_text(token, name, inviter, expires_at):
    url = link(token)
    when = time.strftime("%-d/%-m", time.localtime(expires_at))
    hi = f"Hej {name}!" if name else "Hej!"
    text = (f"{hi}\n\n{inviter} har bjudit in dig till Filmkväll – en sida för att hitta kvällens film, "
            f"se vad som finns i Plex och titta direkt i webbläsaren.\n\nSkapa ditt konto här (länken gäller till {when}):\n"
            f"{url}\n\nVälkommen!\n")
    e = html.escape
    body = f"""<!doctype html><html><body style="margin:0;background:#0d0d10;font-family:Helvetica,Arial,sans-serif;color:#f2efe8">
<div style="max-width:520px;margin:0 auto;padding:32px 24px">
<p style="font-size:20px;font-weight:700;color:#f5c400;margin:0 0 20px">🎬 Filmkväll</p>
<p style="font-size:17px;margin:0 0 12px">{e(hi)}</p>
<p style="font-size:16px;line-height:1.5;margin:0 0 24px;color:#d6d2ca">{e(inviter)} har bjudit in dig till Filmkväll – en sida för att hitta kvällens film, se vad som finns i Plex och titta direkt i webbläsaren.</p>
<p style="margin:0 0 24px"><a href="{e(url)}" style="display:inline-block;background:#f5c400;color:#111;text-decoration:none;font-weight:700;padding:13px 22px;border-radius:10px">Skapa ditt konto</a></p>
<p style="font-size:13px;color:#8d8a83;margin:0">Länken gäller till {e(when)}. Fungerar inte knappen? Kopiera adressen:<br><span style="color:#b9b5ad">{e(url)}</span></p>
</div></body></html>"""
    return "Du är inbjuden till Filmkväll", text, body


async def send(iid, token, to, inviter):
    r = db.connect().execute("SELECT * FROM invites WHERE id=?", (iid,)).fetchone()
    subject, text, body = email_text(token, r["name"], inviter, r["expires_at"])
    await mailer.send(to, subject, text, body)
    conn = db.connect()
    conn.execute("UPDATE invites SET sent_at=?, email=COALESCE(email, ?) WHERE id=?", (int(time.time()), to.lower(), iid))
    conn.commit()
