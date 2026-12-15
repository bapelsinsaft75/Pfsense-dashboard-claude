"""Uppdatera Filmkväll från webbsidan.

Bara Plex-serverns ägare kan starta det, och bara efter att ha skrivit in en 6-siffrig kod som mejlas
till ägarens e-post. Själva uppdateringen görs av ett separat verktyg (t.ex. Watchtower med HTTP-API),
så Filmkväll behöver ingen åtkomst till Docker.
"""
import asyncio
import hashlib
import hmac
import html
import logging
import secrets
import time
import urllib.parse

import httpx

from . import config, db, mailer, mfa

log = logging.getLogger("app.selfupdate")

STARTED_AT = int(time.time())
CODE_TTL = 10 * 60
MAX_TRIES = 5
_CH = {}          # challenge-hash -> {user_id, code_hash, expires, tries}
_STATE = {"running": False, "at": 0, "error": None}


def _h(s):
    return hashlib.sha256(str(s).encode()).hexdigest()


def configured():
    return bool(config.UPDATE_URL)


def allowed(u):
    """Bara Plex-serverns ägare (inte andra administratörer eller e-postkonton)."""
    if not u:
        return False
    keys = u.keys()
    return bool(u["is_admin"] and "plex_owner" in keys and u["plex_owner"]
                and not ("disabled" in keys and u["disabled"]))


def status(u):
    last = db.get_meta("selfupdate_last") or ""
    return {"configured": configured(), "allowed": allowed(u), "mail": mailer.configured(),
            "email": mfa.mask(u["email"]) if u and u["email"] else None,
            "build": (config.APP_BUILD or "dev")[:7], "started": STARTED_AT,
            "running": _STATE["running"], "error": _STATE["error"], "last": last}


def _email(code, name):
    text = (f"Hej {name}!\n\nNågon (förhoppningsvis du) vill uppdatera Filmkväll. Koden är: {code}\n\n"
            f"Koden gäller i {CODE_TTL // 60} minuter. Var det inte du? Strunta i mejlet och byt lösenord på ditt Plex-konto.\n")
    e = html.escape
    body = f"""<!doctype html><html><body style="margin:0;background:#0d0d10;font-family:Helvetica,Arial,sans-serif;color:#f2efe8">
<div style="max-width:480px;margin:0 auto;padding:32px 24px">
<p style="font-size:20px;font-weight:700;color:#f5c400;margin:0 0 18px">🎬 Filmkväll</p>
<p style="font-size:16px;margin:0 0 14px">Hej {e(name)}!</p>
<p style="font-size:15px;line-height:1.5;margin:0 0 18px;color:#d6d2ca">Någon vill uppdatera Filmkväll. Bekräfta med koden:</p>
<p style="font-size:34px;letter-spacing:8px;font-weight:700;margin:0 0 22px;color:#f5c400;font-family:Menlo,Consolas,monospace">{e(code)}</p>
<p style="font-size:13px;line-height:1.5;color:#8d8a83;margin:0">Koden gäller i {CODE_TTL // 60} minuter. Var det inte du? Strunta i mejlet och byt lösenord på ditt Plex-konto.</p>
</div></body></html>"""
    return f"{code} – bekräfta uppdatering av Filmkväll", text, body


async def start(u):
    now = time.time()
    for k in [k for k, v in _CH.items() if v["expires"] < now or v["user_id"] == u["id"]]:
        _CH.pop(k, None)
    cid = secrets.token_urlsafe(24)
    code = f"{secrets.randbelow(1_000_000):06d}"
    _CH[_h(cid)] = {"user_id": u["id"], "code_hash": _h(code), "expires": now + CODE_TTL, "tries": 0}
    subject, text, body = _email(code, u["username"] or "")
    await mailer.send(u["email"], subject, text, body)
    return cid


def verify(u, cid, code):
    c = _CH.get(_h(cid or ""))
    if not c or c["user_id"] != u["id"]:
        return "Koden har gått ut. Börja om."
    if c["expires"] < time.time():
        _CH.pop(_h(cid), None)
        return "Koden har gått ut. Börja om."
    if c["tries"] >= MAX_TRIES:
        _CH.pop(_h(cid), None)
        return "För många felaktiga koder. Börja om."
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    if not hmac.compare_digest(_h(code), c["code_hash"]):
        c["tries"] += 1
        left = MAX_TRIES - c["tries"]
        return "Fel kod." + (f" {left} försök kvar." if left > 0 else " Börja om.")
    _CH.pop(_h(cid), None)
    return None


async def _run():
    url = config.UPDATE_URL
    if config.UPDATE_IMAGE:
        url += ("&" if "?" in url else "?") + "image=" + urllib.parse.quote(config.UPDATE_IMAGE, safe="")
    headers = {"Authorization": "Bearer " + config.UPDATE_TOKEN} if config.UPDATE_TOKEN else {}
    try:
        # Verktyget hämtar den nya imagen och startar om containern – då försvinner den här processen,
        # så ett avbrutet anrop är normalt.
        async with httpx.AsyncClient(timeout=httpx.Timeout(600, connect=10)) as c:
            r = await c.post(url, headers=headers)
        if r.status_code >= 400:
            _STATE["error"] = "Uppdateringsverktyget svarade %s." % r.status_code
            log.warning("Uppdatering: verktyget svarade %s", r.status_code)
        else:
            log.info("Uppdatering: klart (ingen ny version, eller containern startas om strax)")
    except (httpx.ConnectError, httpx.ConnectTimeout) as ex:
        _STATE["error"] = "Kunde inte nå uppdateringsverktyget (UPDATE_URL)."
        log.warning("Uppdatering: kunde inte nå verktyget: %s", ex)
    except Exception as ex:  # noqa: BLE001 – avbruten anslutning när containern startas om
        log.info("Uppdatering: anslutningen bröts (%s) – troligen startas containern om", type(ex).__name__)
    finally:
        _STATE["running"] = False


def launch(u):
    if _STATE["running"]:
        return False
    _STATE.update(running=True, at=int(time.time()), error=None)
    db.set_meta("selfupdate_last", time.strftime("%Y-%m-%d %H:%M", time.localtime()) + " av " + (u["username"] or ""))
    log.info("Uppdatering startad av %s", u["username"])
    asyncio.create_task(_run())
    return True
