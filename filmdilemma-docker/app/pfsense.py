"""Skriver blockerade IP-adresser och nät till ett alias i pfSense (REST API-paketet, /api/v2).

Filmkväll äger bara aliaset PFSENSE_ALIAS (standard filmkvall_block) och skapar det själv om det saknas.
Brandväggsregeln som använder aliaset (Block, källa = aliaset, till HAProxy) lägger admin själv in i pfSense.
E-postblockeringar stannar i Filmkväll."""
import asyncio
import ipaddress
import logging
import time

import httpx

from . import blocklist, config, db

log = logging.getLogger("app.pfsense")
TIMEOUT = httpx.Timeout(15, connect=6)
_lock = asyncio.Lock()


class PfError(Exception):
    pass


def configured():
    return bool(config.PFSENSE_URL and config.PFSENSE_API_KEY)


async def _req(c, method, path, **kw):
    try:
        r = await c.request(method, config.PFSENSE_URL + path, **kw)
    except httpx.HTTPError as ex:
        raise PfError(f"Ingen kontakt med pfSense: {ex}") from None
    try:
        j = r.json()
    except ValueError:
        j = {}
    if r.status_code == 401:
        raise PfError("pfSense nekade API-nyckeln (401). Kontrollera PFSENSE_API_KEY.")
    if r.status_code == 403:
        raise PfError("API-nyckelns användare saknar behörighet (403). Ge den rättigheterna för "
                      "firewall/alias, firewall/aliases och firewall/apply.")
    if r.status_code >= 300:
        raise PfError(f"pfSense svarade {r.status_code}: {(j.get('message') if isinstance(j, dict) else '') or r.text[:160]}")
    return j.get("data") if isinstance(j, dict) else None


def _client():
    return httpx.AsyncClient(timeout=TIMEOUT, verify=config.PFSENSE_VERIFY_TLS,
                             headers={"X-API-Key": config.PFSENSE_API_KEY, "Accept": "application/json"})


def desired():
    """Aktiva IP-/nätblockeringar som CIDR (pfSense-alias av typen network)."""
    out = []
    for b in blocklist.list_all():
        if b["kind"] == "email" or not b["active"]:
            continue
        try:
            n = ipaddress.ip_network(b["value"], strict=False)
        except ValueError:
            continue
        out.append((str(n), ("Filmkväll: " + (b["reason"] or "blockerad"))[:60].replace("||", "|")))
    return out


async def _find_alias(c):
    data = await _req(c, "GET", "/api/v2/firewall/aliases", params={"name": config.PFSENSE_ALIAS})
    for a in data or []:
        if a.get("name") == config.PFSENSE_ALIAS:
            return a
    return None


def _status(**kw):
    st = status()
    st.update(kw)
    db.set_meta("pfsense_status", __import__("json").dumps(st))
    return st


def status():
    import json
    try:
        return json.loads(db.get_meta("pfsense_status") or "{}")
    except ValueError:
        return {}


async def sync():
    """Gör pfSense-aliaset likadant som Filmkvälls blocklista. Returnerar status."""
    if not configured():
        return {"configured": False}
    async with _lock:
        want = desired()
        try:
            async with _client() as c:
                alias = await _find_alias(c)
                addr = [a for a, _ in want]
                det = [d for _, d in want]
                changed = False
                if alias is None:
                    await _req(c, "POST", "/api/v2/firewall/alias", json={
                        "name": config.PFSENSE_ALIAS, "type": "network", "address": addr, "detail": det,
                        "descr": "Blockerade adresser från Filmkväll (ändras automatiskt)"})
                    changed = True
                    log.info("pfSense: skapade alias %s", config.PFSENSE_ALIAS)
                elif alias.get("type") != "network":
                    raise PfError(f"Aliaset {config.PFSENSE_ALIAS} finns redan men är av typen {alias.get('type')}. "
                                  "Ta bort det i pfSense eller välj ett annat namn med PFSENSE_ALIAS.")
                elif sorted(alias.get("address") or []) != sorted(addr):
                    await _req(c, "PATCH", "/api/v2/firewall/alias",
                               json={"id": alias["id"], "address": addr, "detail": det})
                    changed = True
                if changed:
                    await _req(c, "POST", "/api/v2/firewall/apply", json={})
        except PfError as ex:
            log.warning("pfSense-synk: %s", ex)
            return _status(configured=True, ok=False, error=str(ex), at=int(time.time()))
        return _status(configured=True, ok=True, error=None, at=int(time.time()), count=len(want),
                       alias=config.PFSENSE_ALIAS)


def sync_bg():
    if not configured():
        return
    try:
        asyncio.get_running_loop().create_task(sync())
    except RuntimeError:
        pass


async def loop():
    """Synkar var 5:e minut så att utgångna blockeringar försvinner och ändringar i pfSense rättas."""
    await asyncio.sleep(20)
    while True:
        try:
            await sync()
        except Exception as ex:  # noqa: BLE001
            log.warning("pfSense-synk: %s", ex)
        await asyncio.sleep(300)


async def test():
    """Anslutningstest för Anslutningar: version, nyckel, aliaset och synk."""
    r = {"service": "pfsense", "url": config.PFSENSE_URL or None, "configured": configured(), "ok": False,
         "message": "", "details": [], "hint": None, "ms": None}
    if not configured():
        r["message"] = "Inte inställt. Lägg till PFSENSE_URL och PFSENSE_API_KEY i containern."
        return r
    t0 = time.time()
    try:
        async with _client() as c:
            v = await _req(c, "GET", "/api/v2/system/version")
            r["ms"] = int((time.time() - t0) * 1000)
            if isinstance(v, dict):
                r["details"].append("pfSense " + str(v.get("version") or v.get("base") or "").strip())
    except PfError as ex:
        r["message"] = str(ex)
        if "certificate" in str(ex).lower() or "SSL" in str(ex):
            r["hint"] = "pfSense har ett eget certifikat. Låt PFSENSE_VERIFY_TLS vara off (standard)."
        elif "Ingen kontakt" in str(ex):
            r["hint"] = "Kontrollera adressen, t.ex. https://192.168.2.1, och att webbgränssnittet nås från Unraid."
        return r
    st = await sync()
    if not st.get("ok"):
        r["message"] = st.get("error") or "Synken misslyckades."
        return r
    r["ok"] = True
    r["message"] = f"Ansluten. Aliaset {config.PFSENSE_ALIAS} innehåller {st.get('count', 0)} blockerade adresser/nät."
    r["details"].append(f"Lägg i pfSense en regel på WAN ovanför HAProxy-regeln: Block, källa {config.PFSENSE_ALIAS}, "
                        "destination This Firewall, port 443.")
    return r
