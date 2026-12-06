"""Web Push (push-notiser till admins telefon/dator) utan extra bibliotek utöver cryptography.

Kryptering enligt RFC 8291 (aes128gcm) och VAPID enligt RFC 8292. Nyckelparet skapas vid första användningen
och sparas i databasen, så inget behöver ställas in i containern."""
import asyncio
import base64
import json
import logging
import os
import struct
import time
from urllib.parse import urlparse

import httpx
from cryptography.hazmat.primitives import hashes, hmac, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import config, db

log = logging.getLogger("app.push")


def b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s):
    s = s.strip()
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _pub_bytes(key):
    return key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


_vapid = None


def vapid_key():
    """VAPID-nyckeln (skapas en gång och sparas i meta-tabellen)."""
    global _vapid
    if _vapid is None:
        pem = db.get_meta("vapid_private")
        if pem:
            _vapid = serialization.load_pem_private_key(pem.encode(), password=None)
        else:
            _vapid = ec.generate_private_key(ec.SECP256R1())
            db.set_meta("vapid_private", _vapid.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                               serialization.NoEncryption()).decode())
    return _vapid


def public_key():
    return b64u(_pub_bytes(vapid_key()))


def _hmac(key, data):
    h = hmac.HMAC(key, hashes.SHA256())
    h.update(data)
    return h.finalize()


def encrypt(payload, p256dh, auth, salt=None, as_key=None):
    """Krypterar payload för en prenumeration (RFC 8291). Returnerar kroppen att skicka."""
    ua_pub = unb64u(p256dh)
    auth_secret = unb64u(auth)
    as_key = as_key or ec.generate_private_key(ec.SECP256R1())
    as_pub = _pub_bytes(as_key)
    ua_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub)
    shared = as_key.exchange(ec.ECDH(), ua_key)
    ikm = _hmac(_hmac(auth_secret, shared), b"WebPush: info\x00" + ua_pub + as_pub + b"\x01")
    salt = salt or os.urandom(16)
    prk = _hmac(salt, ikm)
    cek = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    ct = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
    return salt + struct.pack(">I", 4096) + bytes([len(as_pub)]) + as_pub + ct


def subject():
    """VAPID 'sub': VAPID_SUBJECT, annars PUBLIC_URL om https, annars sidans https-adress som sparats när
    en enhet slog på push. Apple nekar påhittade mailto-adresser (BadJwtToken)."""
    v = (os.environ.get("VAPID_SUBJECT") or "").strip()
    if v.startswith(("https://", "mailto:")):
        return v
    if config.PUBLIC_URL.startswith("https://"):
        return config.PUBLIC_URL
    seen = db.get_meta("push_origin") or ""
    return seen if seen.startswith("https://") else "mailto:filmkvall@example.invalid"


def remember_origin(origin):
    """Sparar sidans publika https-adress (t.ex. https://blomback.me) som VAPID-subject."""
    try:
        u = urlparse(str(origin or ""))
    except ValueError:
        return
    if u.scheme == "https" and u.hostname and "." in u.hostname and not u.path.strip("/"):
        o = f"https://{u.netloc}"
        if db.get_meta("push_origin") != o:
            db.set_meta("push_origin", o)


def _vapid_header(endpoint):
    u = urlparse(endpoint)
    sub = subject()
    header = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    claims = b64u(json.dumps({"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + 12 * 3600, "sub": sub},
                             separators=(",", ":")).encode())
    signing = f"{header}.{claims}".encode()
    r, s = decode_dss_signature(vapid_key().sign(signing, ec.ECDSA(hashes.SHA256())))
    jwt = f"{header}.{claims}.{b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
    return f"vapid t={jwt}, k={public_key()}"


async def send(sub, data, client=None, detail=False):
    """Skickar till en prenumeration. Returnerar HTTP-status (404/410 = prenumerationen finns inte längre)."""
    body = encrypt(json.dumps(data, ensure_ascii=False).encode(), sub["p256dh"], sub["auth"])
    headers = {"Authorization": _vapid_header(sub["endpoint"]), "Content-Encoding": "aes128gcm",
               "Content-Type": "application/octet-stream", "TTL": "86400", "Urgency": "high"}
    own = client is None
    client = client or httpx.AsyncClient(timeout=15)
    try:
        r = await client.post(sub["endpoint"], content=body, headers=headers)
        if r.status_code >= 300:
            reason = ""
            try:
                j = r.json()
                reason = str(j.get("reason") or j.get("message") or j.get("error") or "")
            except Exception:  # noqa: BLE001
                reason = (r.text or "")[:120]
            log.warning("Push till %s gav HTTP %s %s", urlparse(sub["endpoint"]).netloc, r.status_code, reason)
            return (r.status_code, reason[:160]) if detail else r.status_code
        return (r.status_code, "") if detail else r.status_code
    finally:
        if own:
            await client.aclose()


async def notify_admins(title, body, url="/anvandare#varningar", tag=None, errors=None):
    """Push till alla administratörers enheter som slagit på notiser."""
    conn = db.connect()
    subs = conn.execute("""SELECT s.* FROM push_subs s JOIN users u ON u.id=s.user_id
                           WHERE u.is_admin=1 AND COALESCE(u.blocked,0)=0""").fetchall()
    if not subs:
        return 0
    data = {"title": title, "body": body, "url": url, "tag": tag or "filmkvall-alert"}
    sent = 0
    async with httpx.AsyncClient(timeout=15) as client:
        for s in subs:
            try:
                st, why = await send(s, data, client, detail=True)
            except Exception as e:  # noqa: BLE001
                log.warning("Push till %s misslyckades: %s", urlparse(s["endpoint"]).netloc, e)
                if errors is not None:
                    errors.append({"host": urlparse(s["endpoint"]).netloc, "status": 0, "reason": type(e).__name__ + ": " + str(e)[:120]})
                continue
            if st >= 300 and errors is not None:
                errors.append({"host": urlparse(s["endpoint"]).netloc, "status": st, "reason": why})
            if st in (404, 410):
                conn.execute("DELETE FROM push_subs WHERE endpoint=?", (s["endpoint"],))
            elif 200 <= st < 300:
                sent += 1
                conn.execute("UPDATE push_subs SET last_ok=? WHERE endpoint=?", (int(time.time()), s["endpoint"]))
    conn.commit()
    return sent


def notify_admins_bg(title, body, url="/anvandare#varningar", tag=None):
    """Startar notify_admins i bakgrunden (från vanlig kod som körs i appens event loop)."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    loop.create_task(notify_admins(title, body, url, tag))


async def notify_users(user_ids, title, body, url="/", tag=None):
    """Push till vissa användares enheter (de som slagit på notiser). Returnerar antal enheter som tog emot."""
    ids = sorted({int(i) for i in user_ids if i})
    if not ids:
        return 0
    conn = db.connect()
    subs = conn.execute(f"""SELECT s.* FROM push_subs s JOIN users u ON u.id=s.user_id
                            WHERE s.user_id IN ({','.join('?' * len(ids))}) AND COALESCE(u.blocked,0)=0
                            AND COALESCE(u.disabled,0)=0""", ids).fetchall()
    if not subs:
        return 0
    data = {"title": title, "body": body, "url": url, "tag": tag or "filmkvall"}
    sent = 0
    async with httpx.AsyncClient(timeout=15) as client:
        for s in subs:
            try:
                st = await send(s, data, client)
            except Exception as e:  # noqa: BLE001
                log.warning("Push till %s misslyckades: %s", urlparse(s["endpoint"]).netloc, e)
                continue
            if st in (404, 410):
                conn.execute("DELETE FROM push_subs WHERE endpoint=?", (s["endpoint"],))
            elif 200 <= st < 300:
                sent += 1
                conn.execute("UPDATE push_subs SET last_ok=? WHERE endpoint=?", (int(time.time()), s["endpoint"]))
    conn.commit()
    return sent


def notify_users_bg(user_ids, title, body, url="/", tag=None):
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    loop.create_task(notify_users(user_ids, title, body, url, tag))
