"""Anslutningstest för administratören: Plex, Seerr och qBittorrent.

Varje test returnerar {service, ok, configured, url, message, details: [...], hint}.
Nycklar och lösenord skickas aldrig tillbaka till webbläsaren.
"""
import time
import urllib.parse

import httpx

from . import config, db, plex

TIMEOUT = httpx.Timeout(8, connect=5)


def qbit_name(q):
    """Visningsnamn för en qBittorrent: namnet som valts under Anslutningar, annars mallens/standardnamnet."""
    return (db.get_meta(f"{q['id']}_name") or "").strip() or q["name"]


def _result(service, url, configured=True):
    return {"service": service, "url": url or None, "configured": configured, "ok": False,
            "message": "", "details": [], "hint": None, "ms": None}


def _explain(ex, url):
    """Gör om nätverksfel till svenska med ett förslag."""
    host = urllib.parse.urlparse(url).netloc or url
    text = str(ex)
    if isinstance(ex, httpx.ConnectTimeout) or isinstance(ex, httpx.ReadTimeout) or "timed out" in text:
        return (f"Ingen kontakt med {host} inom några sekunder.",
                "Kontrollera IP-adress och port. Ligger tjänsten på samma Unraid i Bridge-läge behöver "
                "Settings → Docker → Host access to custom networks vara Enabled.")
    if "Connection refused" in text or "Errno 111" in text or \
            (isinstance(ex, httpx.ConnectError) and "All connection attempts failed" in text):
        return (f"{host} svarar inte på den porten (connection refused).",
                "Servern nås men inget lyssnar på porten. Kontrollera porten i containerns portmappning "
                "under Docker (siffran före pilen, t.ex. 5050 i 0.0.0.0:5050->5055).")
    if "Name or service not known" in text or "nodename nor servname" in text or "getaddrinfo" in text:
        return (f"Namnet {host} kunde inte slås upp.", "Använd IP-adressen i stället för ett namn.")
    if "SSL" in text or "certificate" in text.lower():
        return (f"TLS/SSL-fel mot {host}: {text}", "Prova http:// i stället för https:// för interna adresser.")
    return (f"Kunde inte ansluta till {host}: {text}", None)


async def test_plex(srv=None):
    srv = srv or plex.PRIMARY
    sfx = "" if srv is plex.PRIMARY else "_2"
    r = _result("plex" if not sfx else "plex2", srv.url, bool(srv.url and srv.token))
    if not r["configured"]:
        r["message"] = f"Plex är inte inställt (PLEX_URL{sfx} och PLEX_TOKEN{sfx})."
        return r
    t0 = time.monotonic()
    try:
        async with plex.lan_client(TIMEOUT) as c:
            idr = await c.get(f"{srv.url}/identity", headers={"Accept": "application/json"})
            r["ms"] = round((time.monotonic() - t0) * 1000)
            if idr.status_code != 200:
                r["message"] = f"Plex svarade {idr.status_code} på /identity."
                r["hint"] = f"Kontrollera att PLEX_URL{sfx} pekar på Plex Media Server (oftast port 32400)."
                return r
            ident = idr.json().get("MediaContainer", {})
            r["details"].append(f"Plex Media Server {ident.get('version') or ''}".strip())
            secs = await c.get(f"{srv.url}/library/sections", headers=plex._headers(srv.token))
            if secs.status_code in (401, 403):
                r["message"] = f"Servern nås, men PLEX_TOKEN{sfx} godkänns inte."
                r["hint"] = "Hämta en ny token från Plex (Hämta XML för en titel → X-Plex-Token i adressen)."
                return r
            secs.raise_for_status()
            dirs = secs.json().get("MediaContainer", {}).get("Directory") or []
            r["details"].append(f"{len(dirs)} bibliotek: " + ", ".join(d.get("title", "?") for d in dirs[:8])
                                + (" …" if len(dirs) > 8 else ""))
            mid = await plex.server_identity(srv)
            if mid:
                r["details"].append("Serverns id hittat (används för att kontrollera vilka Plex-konton som får logga in)")
    except (httpx.HTTPError, ValueError) as ex:
        r["message"], r["hint"] = _explain(ex, srv.url)
        return r
    r["ok"] = True
    r["message"] = "Anslutningen till Plex fungerar."
    return r


async def test_seerr():
    r = _result("seerr", config.SEERR_URL, bool(config.SEERR_URL and config.SEERR_API_KEY))
    if not r["configured"]:
        r["message"] = "Seerr är inte inställt (SEERR_URL och SEERR_API_KEY)."
        return r
    h = plex._seerr_headers()
    t0 = time.monotonic()
    try:
        async with plex.lan_client(TIMEOUT) as c:
            st = await c.get(f"{config.SEERR_URL}/api/v1/status")
            r["ms"] = round((time.monotonic() - t0) * 1000)
            if st.status_code != 200:
                r["message"] = f"Seerr svarade {st.status_code} på /api/v1/status."
                r["hint"] = "Kontrollera att SEERR_URL är adressen till Seerr (t.ex. http://192.168.2.56:5050)."
                return r
            r["details"].append(f"Seerr {st.json().get('version') or ''}".strip())
            users = await c.get(f"{config.SEERR_URL}/api/v1/user", params={"take": 100}, headers=h)
            if users.status_code in (401, 403):
                r["message"] = "Seerr nås, men API-nyckeln godkänns inte."
                r["hint"] = "Kopiera nyckeln igen från Seerr: Settings → General → API Key."
                return r
            users.raise_for_status()
            ud = users.json()
            n = (ud.get("pageInfo") or {}).get("results") or len(ud.get("results") or [])
            r["details"].append(f"{n} användare i Seerr")
            shared = config.shared_seerr_user()
            if shared:
                sid = await plex.shared_seerr_id(c)
                if not sid:
                    r["message"] = f"Seerr nås, men användaren {shared} (SEERR_REQUEST_USER) finns inte i Seerr."
                    r["hint"] = ("Skapa Plex-användaren, dela servern med den och importera den i Seerr under "
                                 "Users → Import Plex Users. Ge den rätt att önska filmer och serier (gärna Auto-Approve).")
                    return r
                r["details"].append(f"Alla Plex-kontons önskningar går via Seerr-användaren {shared}")
            for kind, name in (("radarr", "Radarr"), ("sonarr", "Sonarr")):
                s = await c.get(f"{config.SEERR_URL}/api/v1/settings/{kind}", headers=h)
                if s.status_code == 200:
                    servers = s.json() or []
                    r["details"].append(f"{name}: " + (", ".join(x.get("name") or "?" for x in servers)
                                                       if servers else "inte kopplat i Seerr"))
    except (httpx.HTTPError, ValueError) as ex:
        r["message"], r["hint"] = _explain(ex, config.SEERR_URL)
        return r
    r["ok"] = True
    r["message"] = "Anslutningen till Seerr fungerar."
    if any(d.endswith("inte kopplat i Seerr") for d in r["details"]):
        r["hint"] = "Koppla Radarr/Sonarr i Seerr under Settings → Services för att se sökning och nedladdning."
    return r


async def test_qbittorrent(q):
    url = q["url"]
    r = _result(q["id"], url, bool(url))
    if not url:
        r["message"] = (f"{qbit_name(q)} är inte inställt ({q['env']}_URL). Valfritt – utan det används Seerrs uppgifter.")
        return r
    t0 = time.monotonic()
    hdr = {"Referer": url, "Origin": url}
    try:
        async with plex.lan_client(TIMEOUT) as c:
            # 1. Behövs inloggning alls? (t.ex. när ditt nät är vitlistat i qBittorrent)
            ver = await c.get(f"{url}/api/v2/app/version", headers=hdr)
            r["ms"] = round((time.monotonic() - t0) * 1000)
            cookies = {}
            if ver.status_code == 200:
                r["details"].append("Ingen inloggning behövs (adressen är vitlistad i qBittorrent)")
            elif ver.status_code in (401, 403):
                if not q["username"]:
                    r["message"] = "qBittorrent nås, men kräver inloggning."
                    r["hint"] = f"Fyll i {q['env']}_USERNAME och {q['env']}_PASSWORD."
                    return r
                ok, sid, why = await qbit_login(c, q)
                if not ok:
                    r["message"] = why["message"]
                    r["hint"] = why["hint"]
                    r["details"].append(why["answer"])
                    return r
                cookies = sid or {}
                r["details"].append("Inloggning godkänd")
                ver = await c.get(f"{url}/api/v2/app/version", headers=hdr, cookies=cookies)
                if ver.status_code != 200:
                    r["message"] = f"Inloggningen godkändes, men qBittorrent svarade {ver.status_code} efteråt."
                    r["hint"] = ("Stäng av Enable Host header validation eller lägg till adressen under Server domains "
                                 "i qBittorrent (Verktyg → Alternativ → Webbgränssnitt).")
                    return r
            else:
                r["message"] = f"qBittorrent svarade {ver.status_code}."
                r["hint"] = f"Kontrollera att {q['env']}_URL är adressen till qBittorrents webbgränssnitt."
                return r
            r["details"].insert(0, f"qBittorrent {ver.text.strip()}")
            tr = await c.get(f"{url}/api/v2/torrents/info", headers=hdr, cookies=cookies)
            if tr.status_code == 200:
                ts = tr.json()
                active = sum(1 for t in ts if t.get("state") in ("downloading", "forcedDL", "metaDL", "stalledDL", "queuedDL"))
                r["details"].append(f"{len(ts)} torrents, varav {active} som laddar ner eller väntar")
    except (httpx.HTTPError, ValueError) as ex:
        r["message"], r["hint"] = _explain(ex, url)
        return r
    r["ok"] = True
    r["message"] = f"Anslutningen till {qbit_name(q)} fungerar."
    return r


async def qbit_login(c, q):
    """Loggar in i en qBittorrent (q från config.QBITTORRENTS). Returnerar (ok, kakor, förklaring vid fel)."""
    url = q["url"]
    lr = await c.post(f"{url}/api/v2/auth/login", headers={"Referer": url, "Origin": url},
                      data={"username": q["username"], "password": q["password"] or ""})
    body = (lr.text or "").strip()
    # Kakans namn är "SID" i äldre versioner och t.ex. "QBT_SID_8080" i nyare
    sid = {k: v for k, v in lr.cookies.items() if "SID" in k.upper()}
    answer = f"qBittorrent svarade: {lr.status_code} {body[:60] or '(tomt)'}"
    # Lyckad inloggning: "Ok." (äldre) eller en SID-cookie / 204 (nyare versioner)
    if lr.status_code in (200, 204) and (sid or body.lower().startswith("ok")):
        return True, sid, None
    if lr.status_code == 403:
        return False, None, {"message": "qBittorrent har tillfälligt spärrat inloggningen efter för många felförsök.",
                             "hint": "Vänta en stund (eller starta om qBittorrent) och kontrollera användarnamn och lösenord.",
                             "answer": answer}
    if lr.status_code == 401:
        return False, None, {"message": "qBittorrent nekade inloggningen (401).",
                             "hint": "Stäng av Enable Host header validation eller lägg till adressen under Server domains "
                                     "i qBittorrent (Verktyg → Alternativ → Webbgränssnitt).", "answer": answer}
    return False, None, {"message": "qBittorrent nås, men användarnamn eller lösenord är fel.",
                         "hint": "Använd exakt samma inloggning som i qBittorrents webbgränssnitt (skiftlägeskänsligt, "
                                 "inga mellanslag före eller efter). I nyare qBittorrent finns ett tillfälligt lösenord i "
                                 "containerns logg tills du sätter ett eget under Verktyg → Alternativ → Webbgränssnitt.",
                         "answer": answer}


async def test_arr(kind):
    from . import arr
    conf = arr.cfg(kind)
    name = conf["name"]
    r = _result(kind, conf["url"], arr.configured(kind))
    if not r["configured"]:
        r["message"] = (f"{name} är inte inställt ({kind.upper()}_URL och {kind.upper()}_API_KEY). Behövs för att "
                        f"e-postkonton ska kunna önska {'serier' if kind == 'sonarr' else 'filmer'}.")
        return r
    t0 = time.monotonic()
    try:
        async with plex.lan_client(TIMEOUT) as c:
            st = await c.get(f"{conf['url']}/api/v3/system/status", headers={"X-Api-Key": conf["key"]})
            r["ms"] = round((time.monotonic() - t0) * 1000)
            if st.status_code in (401, 403):
                r["message"] = f"{name} nås, men API-nyckeln godkänns inte."
                r["hint"] = f"Kopiera nyckeln igen från {name}: Settings → General → API Key."
                return r
            if st.status_code != 200:
                r["message"] = f"{name} svarade {st.status_code}."
                r["hint"] = f"Kontrollera att {kind.upper()}_URL är adressen till {name} (utan /api på slutet)."
                return r
            r["details"].append(f"{name} {st.json().get('version') or ''}".strip())
            try:
                prof, root = await arr.profile_and_root(c, kind)
            except arr.ArrError as ex:
                r["message"] = str(ex)
                r["hint"] = (f"Ange en befintlig profil i {kind.upper()}_QUALITY_PROFILE och mapp i "
                             f"{kind.upper()}_ROOT_FOLDER, eller lämna dem tomma för att använda den första.")
                return r
            free = root.get("freeSpace")
            r["details"].append(f"Kvalitetsprofil: {prof['name']}")
            r["details"].append(f"Mapp: {root['path']}" + (f" ({free / 1e12:.1f} TB ledigt)".replace(".", ",")
                                                          if free else ""))
            q = await c.get(f"{conf['url']}/api/v3/queue", params={"pageSize": 1}, headers={"X-Api-Key": conf["key"]})
            if q.status_code == 200:
                r["details"].append(f"{q.json().get('totalRecords', 0)} i nedladdningskön")
    except (httpx.HTTPError, ValueError) as ex:
        r["message"], r["hint"] = _explain(ex, conf["url"])
        return r
    r["ok"] = True
    r["message"] = f"Anslutningen till {name} fungerar."
    return r


async def test_tvdb():
    from . import tvdb
    r = _result("tvdb", tvdb.API, tvdb.configured())
    if not r["configured"]:
        r["message"] = "TheTVDB är inte inställt (TVDB_API_KEY, och TVDB_PIN för prenumerationsnycklar). Valfritt: ger fler serieförslag."
        return r
    try:
        ms, n_genres, name = await tvdb.test()
    except tvdb.TvdbError as ex:
        r["message"] = str(ex)
        r["hint"] = "Kontrollera TVDB_API_KEY (och TVDB_PIN) under thetvdb.com → Dashboard → Account → API Keys."
        return r
    except httpx.HTTPError as ex:
        r["message"], r["hint"] = _explain(ex, tvdb.API)
        return r
    r["ms"] = ms
    r["details"] += [f"{n_genres} genrer", f"Testserie: {name}" if name else "Inloggning ok"]
    if tvdb.PIN:
        r["details"].append("Med PIN (prenumeration)")
    r["ok"] = True
    r["message"] = "Anslutningen till TheTVDB fungerar. Serieförslag hämtas även därifrån."
    return r


async def test_imdb():
    from . import imdb
    st = imdb.status()
    r = _result("imdb", imdb.BASE, st["enabled"])
    if not st["enabled"]:
        r["message"] = "IMDb-data är avstängt (IMDB=off)."
        return r
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True) as c:
            h = await c.head(f"{imdb.BASE}/title.ratings.tsv.gz")
        r["ms"] = round((time.monotonic() - t0) * 1000)
        reach = h.status_code == 200
    except httpx.HTTPError as ex:
        reach = False
        r["hint"] = _explain(ex, imdb.BASE)[0]
    fmt = lambda ts: time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "aldrig"
    r["details"] += [f"{st['titles']:,} titlar (minst {st['min_votes']} röster)".replace(",", " "),
                     f"Titlar hämtade: {fmt(st['full_at'])}", f"Betyg uppdaterade: {fmt(st['ratings_at'])}"]
    if st["running"]:
        r["details"].append(f"Hämtar just nu: {st['step']}")
    if st["error"]:
        r["details"].append(f"Senaste fel: {st['error']}")
    if not reach:
        r["message"] = "datasets.imdbws.com nås inte från containern."
        return r
    if not st["titles"]:
        r["ok"] = True
        r["message"] = "IMDb nås. Datafilerna hämtas" + (" just nu." if st["running"] else " inom en timme efter start.")
        return r
    r["ok"] = True
    r["message"] = "IMDb-data finns och uppdateras automatiskt."
    return r


def get_test(service):
    if service == "tvdb":
        return test_tvdb
    if service == "imdb":
        return test_imdb
    if service == "plex":
        return test_plex
    if service == "plex2":
        return lambda: test_plex(plex.SECOND)
    if service == "seerr":
        return test_seerr
    if service in ("radarr", "sonarr"):
        return lambda: test_arr(service)
    q = next((x for x in config.QBITTORRENTS if x["id"] == service), None)
    if q:
        return lambda: test_qbittorrent(q)
    return None
