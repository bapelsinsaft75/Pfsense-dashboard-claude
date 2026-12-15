"""Plex: inloggning (PIN-flöde), synk av bibliotek och sett-historik, samt filmönskningar."""
import asyncio
import logging
import os
import re
import threading
import time
import urllib.parse

import httpx

from . import config, crypt, db

log = logging.getLogger("plex")
PLEX_TV = os.environ.get("PLEX_TV_API", "https://plex.tv/api/v2")  # kan bytas ut vid test
PRODUCT = "Film Dilemma (lokal)"


class PlexError(Exception):
    pass


def _headers(token=None):
    h = {
        "Accept": "application/json",
        "X-Plex-Product": PRODUCT,
        "X-Plex-Client-Identifier": config.plex_client_id(),
        "X-Plex-Version": "1.0",
        "X-Plex-Platform": "Web",
        "X-Plex-Device-Name": "Film Dilemma",
    }
    if token:
        h["X-Plex-Token"] = token
    return h


def _client():
    """Klient mot plex.tv (certifikat kontrolleras)."""
    return httpx.AsyncClient(timeout=20)


_LAN_SUFFIXES = (".local", ".lan", ".home", ".internal", ".home.arpa", ".localdomain")
_TLS_LAX_HOSTS = {h.strip().lower() for h in os.environ.get("TLS_INSECURE_HOSTS", "").split(",") if h.strip()}


def is_lan_host(host):
    """Adress på ditt eget nät (privat IP, localhost, namn utan punkt eller .local/.lan …)?"""
    import ipaddress
    host = (host or "").strip("[]").lower()
    if host in _TLS_LAX_HOSTS:
        return True
    try:
        a = ipaddress.ip_address(host)
        return a.is_private or a.is_loopback or a.is_link_local
    except ValueError:
        return "." not in host or host.endswith(_LAN_SUFFIXES)


class _LanTransport(httpx.AsyncBaseTransport):
    """Kontrollerar certifikatet för allt utom adresser på ditt eget nät (där Plex, Seerr och Radarr ofta har
    egensignerade certifikat). Då kan en token inte avlyssnas om en adress pekar ut på internet.
    Egna värdnamn med egensignerat certifikat kan läggas i TLS_INSECURE_HOSTS (kommaseparerat)."""

    def __init__(self):
        self._strict = httpx.AsyncHTTPTransport()
        self._lax = httpx.AsyncHTTPTransport(verify=False)

    async def handle_async_request(self, request):
        t = self._lax if is_lan_host(request.url.host) else self._strict
        return await t.handle_async_request(request)

    async def aclose(self):
        await self._strict.aclose()
        await self._lax.aclose()


def lan_client(timeout=20, **kw):
    """Klient mot tjänster på ditt LAN (Plex-server, Seerr, Radarr, qBittorrent)."""
    return httpx.AsyncClient(timeout=timeout, transport=_LanTransport(), **kw)


def _lan_client():
    return lan_client()


# ---------- Servrar ----------
# Huvudservern (PLEX_URL/PLEX_TOKEN) har bibliotek och titlar utan prefix, precis som tidigare.
# En andra server (PLEX_URL_2/PLEX_TOKEN_2) får prefixet "s2:" på biblioteks-id, titel-id och bildsökvägar,
# så att samma id på två servrar aldrig blandas ihop. Anropen skickas till rätt server utifrån prefixet.

class Server:
    def __init__(self, prefix, url, token, name, col, meta_key):
        self.prefix, self.url, self.token, self._name = prefix, url, token, name
        self.col, self.meta_key = col, meta_key       # användarens token-kolumn, meta-nyckel för machineIdentifier

    @property
    def name(self):
        """PLEX_NAME_2, annars serverns eget namn i Plex (sparas vid bibliotekssynken)."""
        return self._name or db.get_meta(self.meta_key + "_name") or ("Plex" if not self.prefix else "Plex 2")

    @property
    def mid(self):
        return db.get_meta(self.meta_key)

    def key(self, raw):
        return f"{self.prefix}{raw}" if raw not in (None, "") else raw


PRIMARY = Server("", config.PLEX_URL, config.PLEX_TOKEN, None, "server_token", "plex_machine_id")
SECOND = Server("s2:", config.PLEX_URL_2, config.PLEX_TOKEN_2, config.PLEX_NAME_2, "server_token2",
                "plex_machine_id_s2")
ADMIN = "__admin__"        # "token" som betyder serverns egen (administratörens) token


def servers():
    """Inställda Plex-servrar (huvudservern först)."""
    return [s for s in (PRIMARY, SECOND) if s.url and s.token]


def configured():
    return bool(servers())


def split(key):
    """(server, id utan prefix) för ett biblioteks-/titel-id eller en bildsökväg. Okänd server -> (None, id)."""
    key = str(key or "")
    if key.startswith("s2:"):
        return (SECOND if SECOND.url and SECOND.token else None), key[3:]
    return (PRIMARY if PRIMARY.url and PRIMARY.token else None), key


_RK = re.compile(r"^(s2:)?\d+$")


def valid_rk(rk):
    return bool(_RK.match(str(rk or "")))


_TAG_FIELDS = ("ratingKey", "parentRatingKey", "grandparentRatingKey", "librarySectionID", "librarySectionKey",
               "thumb", "art", "parentThumb", "grandparentThumb", "grandparentArt")


def tag(srv, it):
    """Sätter serverns prefix på id och bildsökvägar i en Plex-post (huvudservern: oförändrad)."""
    if srv and srv.prefix and isinstance(it, dict):
        for f in _TAG_FIELDS:
            v = it.get(f)
            if v not in (None, "") and not str(v).startswith(srv.prefix):
                it[f] = f"{srv.prefix}{v}"
        it["_server"] = srv.prefix
    return it


def seal_stored_tokens():
    """Krypterar Plex-token som sparades okrypterade av äldre versioner."""
    conn = db.connect()
    rows = conn.execute("""SELECT id, plex_token, server_token, server_token2 FROM users
                           WHERE plex_token IS NOT NULL OR server_token IS NOT NULL OR server_token2 IS NOT NULL""").fetchall()
    n = 0
    for r in rows:
        vals = [r["plex_token"], r["server_token"], r["server_token2"]]
        sealed = [crypt.seal(v) for v in vals]
        if sealed != vals:
            conn.execute("UPDATE users SET plex_token=?, server_token=?, server_token2=? WHERE id=?", (*sealed, r["id"]))
            n += 1
    conn.commit()
    if n:
        log.info("Krypterade sparade Plex-token för %s konton", n)


def user_tokens(urow, fallback=True):
    """Användarens token per server: {prefix: token}. fallback: e-postkonton (inga Plex-token alls) använder
    serverns egen token, som tidigare."""
    toks = {}
    keys = urow.keys() if hasattr(urow, "keys") else urow
    for s in servers():
        t = crypt.unseal(urow[s.col]) if s.col in keys else None
        if t:
            toks[s.prefix] = t
    if not toks and fallback:
        toks = {s.prefix: ADMIN for s in servers()}
    return toks


def tokens_for(user_id, fallback=True):
    row = db.connect().execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return user_tokens(row, fallback) if row else ({s.prefix: ADMIN for s in servers()} if fallback else {})


def tok(srv, token):
    """Token att använda mot srv. token: sträng (gäller huvudservern), ADMIN, eller {prefix: token}."""
    if srv is None:
        return None
    if isinstance(token, dict):
        token = token.get(srv.prefix)
    elif token != ADMIN and srv is not PRIMARY:
        token = None                           # en ensam token hör till huvudservern
    if token == ADMIN:
        return srv.token
    return token


# ---------- Inloggning ----------

async def create_pin():
    async with _client() as c:
        r = await c.post(f"{PLEX_TV}/pins", params={"strong": "true"}, headers=_headers())
        r.raise_for_status()
        pin = r.json()
    forward = f"{config.PUBLIC_URL}/plex-login?pin={pin['id']}"
    q = urllib.parse.urlencode({
        "clientID": config.plex_client_id(),
        "code": pin["code"],
        "context[device][product]": PRODUCT,
        "forwardUrl": forward,
    })
    return {"id": pin["id"], "code": pin["code"], "auth_url": f"https://app.plex.tv/auth#?{q}"}


async def check_pin(pin_id):
    async with _client() as c:
        r = await c.get(f"{PLEX_TV}/pins/{int(pin_id)}", headers=_headers())
        if r.status_code == 404:
            raise PlexError("Inloggningen har gått ut. Försök igen.")
        r.raise_for_status()
        return r.json().get("authToken")


async def server_identity(srv=None):
    """Hämtar och sparar Plex-serverns machineIdentifier (huvudservern om inget annat anges)."""
    srv = srv or PRIMARY
    if not (srv.url and srv.token):
        return None
    mid = srv.mid
    if mid:
        return mid
    async with _lan_client() as c:
        r = await c.get(f"{srv.url}/identity", headers=_headers(srv.token))
        r.raise_for_status()
        mid = r.json()["MediaContainer"]["machineIdentifier"]
    db.set_meta(srv.meta_key, mid)
    return mid


async def _identities():
    """[(server, machineIdentifier)] för de servrar som går att nå."""
    out = []
    for srv in servers():
        try:
            mid = await server_identity(srv)
        except Exception as e:  # noqa: BLE001
            if srv is PRIMARY:
                raise
            log.info("Plex-server %s kunde inte nås: %s", srv.name, e)
            mid = srv.mid
        if mid:
            out.append((srv, mid))
    return out


async def login_with_token(user_token):
    """Kontrollerar att Plex-användaren har tillgång till någon av dina servrar och skapar/uppdaterar kontot."""
    async with _client() as c:
        r = await c.get(f"{PLEX_TV}/user", headers=_headers(user_token))
        if r.status_code == 401:
            raise PlexError("Plex godkände inte inloggningen.")
        r.raise_for_status()
        u = r.json()

        ids = await _identities()
        if not ids:
            raise PlexError("Plex-servern är inte konfigurerad (PLEX_URL och PLEX_TOKEN saknas).")
        r = await c.get(f"{PLEX_TV}/resources", params={"includeHttps": "1", "includeRelay": "0"},
                        headers=_headers(user_token))
        r.raise_for_status()
        res = r.json()
    found = {}
    for srv, mid in ids:
        server = next((x for x in res if x.get("clientIdentifier") == mid), None)
        if server:
            found[srv.prefix] = server
    if not found:
        raise PlexError("Ditt Plex-konto har inte tillgång till den här Plex-servern.")

    owner = 1 if any(x.get("owned") for x in found.values()) else 0
    tokens = {srv.col: ((found[srv.prefix].get("accessToken") or user_token) if srv.prefix in found else None)
              for srv in (PRIMARY, SECOND)}
    conn = db.connect()
    row = conn.execute("SELECT id, admin_granted FROM users WHERE plex_id=?", (u["id"],)).fetchone()
    # Plex-konton: serverns ägare är alltid admin, övriga om administratören gjort dem till admin på sidan
    is_admin = 1 if owner or (row and row["admin_granted"]) else 0
    name = u.get("username") or u.get("title") or u.get("email") or f"plex{u['id']}"
    now = int(time.time())
    if row:
        conn.execute("""UPDATE users SET username=?, email=?, thumb=?, is_admin=?, plex_token=?, server_token=?,
            server_token2=?, last_login=CURRENT_TIMESTAMP, disabled=0, verified_at=?, plex_owner=? WHERE id=?""",
                     (name, u.get("email"), u.get("thumb"), is_admin, crypt.seal(user_token),
                      crypt.seal(tokens["server_token"]), crypt.seal(tokens["server_token2"]), now, owner, row["id"]))
        uid = row["id"]
    else:
        cur = conn.execute("""INSERT INTO users(plex_id,username,email,thumb,is_admin,plex_token,server_token,
            server_token2,last_login,disabled,verified_at,plex_owner) VALUES(?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP,0,?,?)""",
                           (u["id"], name, u.get("email"), u.get("thumb"), is_admin, crypt.seal(user_token),
                            crypt.seal(tokens["server_token"]), crypt.seal(tokens["server_token2"]), now, owner))
        uid = cur.lastrowid
    conn.commit()
    return uid


VERIFY_EVERY = 6 * 3600


async def still_has_access(user_row):
    """Har Plex-kontot fortfarande tillgång till någon av dina servrar? True/False, None om Plex inte gick att nå."""
    token = crypt.unseal(user_row["plex_token"])
    if not token:
        return False
    try:
        mids = {mid for _, mid in await _identities()}
    except Exception:  # noqa: BLE001
        return None
    if not mids:
        return None
    try:
        async with _client() as c:
            r = await c.get(f"{PLEX_TV}/resources", params={"includeHttps": "1", "includeRelay": "0"},
                            headers=_headers(token))
    except httpx.HTTPError:
        return None
    if r.status_code in (401, 403):
        return False
    if r.status_code != 200:
        return None
    return any(s.get("clientIdentifier") in mids for s in r.json())


async def reverify_user(user_row, force=False):
    """Kontrollerar åtkomsten igen (högst var 6:e timme). Spärrar användaren om åtkomsten är borta."""
    from . import accounts, auth
    if accounts.is_local(user_row):        # e-postkonto: inget Plex-konto att kontrollera
        return not user_row["disabled"]
    if not force and time.time() - (user_row["verified_at"] or 0) < VERIFY_EVERY:
        return True
    ok = await still_has_access(user_row)
    conn = db.connect()
    if ok is False:
        auth.revoke_user(user_row["id"])
        log.warning("Plex-kontot %s har inte längre tillgång till servern – utloggad", user_row["username"])
        return False
    if ok:
        conn.execute("UPDATE users SET verified_at=? WHERE id=?", (int(time.time()), user_row["id"]))
        conn.commit()
    return True


# ---------- Import av Plex-användare ----------

def _plex_tv_root():
    """plex.tv utan /api/v2 (de äldre användar- och delnings-API:erna ligger under /api)."""
    return PLEX_TV.rsplit("/api/v2", 1)[0]


def _xml_or_json(r, tag):
    """plex.tv svarar med XML på de äldre API:erna – plocka ut elementen <tag> som dictar (med barn)."""
    ctype = r.headers.get("content-type", "")
    if "json" in ctype:
        data = r.json()
        data = data.get("MediaContainer", data) if isinstance(data, dict) else data
        return data.get(tag, []) if isinstance(data, dict) else data
    import xml.etree.ElementTree as ET
    root = ET.fromstring(r.text)
    out = []
    for e in root.iter(tag):
        d = dict(e.attrib)
        for ch in e:
            d.setdefault(ch.tag, []).append(dict(ch.attrib))
        out.append(d)
    return out


async def _import_server(c, srv, all_keys):
    """Konton med tillgång till en server: (people, pending, ss_ok). people = [{id, name, email, thumb, owner, sections}]."""
    mid = await server_identity(srv)
    root = _plex_tv_root()
    r = await c.get(f"{PLEX_TV}/user", headers=_headers(srv.token))
    if r.status_code == 401:
        raise PlexError("Plex godkände inte PLEX_TOKEN." if srv is PRIMARY else f"Plex godkände inte token för {srv.name}.")
    r.raise_for_status()
    me = r.json()
    r = await c.get(f"{root}/api/users", headers=_headers(srv.token))
    r.raise_for_status()
    friends = _xml_or_json(r, "User")
    shared, ss_list, ss_ok = {}, [], False
    try:
        r = await c.get(f"{root}/api/servers/{mid}/shared_servers", headers=_headers(srv.token))
        if r.status_code == 200:
            ss_ok = True
            for ss in _xml_or_json(r, "SharedServer"):
                ss_list.append(ss)
                secs = [srv.key(str(x.get("key") or x.get("id"))) for x in ss.get("Section", [])
                        if str(x.get("shared", "1")) in ("1", "true", "True")]
                shared[str(ss.get("userID") or ss.get("userId") or "")] = secs
    except Exception as e:  # noqa: BLE001
        log.info("Delade bibliotek kunde inte hämtas från plex.tv: %s", e)
    people = [{"id": int(me["id"]), "name": me.get("username") or me.get("title") or me.get("email"),
               "email": me.get("email"), "thumb": me.get("thumb"), "owner": True, "sections": list(all_keys)}]
    seen = {people[0]["id"]}
    for f in friends:
        servers_ = f.get("Server", [])
        sv = next((x for x in servers_ if x.get("machineIdentifier") == mid), None)
        uid = str(f.get("id"))
        home = str(f.get("home", "0")) in ("1", "true", "True")
        if not sv and uid not in shared and not home:
            continue                      # vän utan tillgång till just den här servern
        if uid in shared:
            secs = shared[uid]
        elif sv and str(sv.get("allLibraries", "0")) in ("1", "true", "True"):
            secs = list(all_keys)
        else:
            secs = None                   # okänt: sätts när personen loggar in
        people.append({"id": int(f["id"]), "name": f.get("username") or f.get("title") or f.get("email") or f"plex{f['id']}",
                       "email": f.get("email") or None, "thumb": f.get("thumb"), "owner": False, "sections": secs})
        seen.add(int(f["id"]))
    # Delningar som bara syns på servern (t.ex. via Plex nya delning) – och inbjudningar som inte accepterats än
    pending = 0
    for ss in ss_list:
        try:
            sid = int(ss.get("userID") or ss.get("userId") or 0)
        except ValueError:
            sid = 0
        accepted = str(ss.get("acceptedAt") or "1") not in ("0", "")
        if not sid or not accepted:
            pending += 1
            continue
        if sid in seen:
            continue
        seen.add(sid)
        people.append({"id": sid, "name": ss.get("username") or ss.get("email") or f"plex{sid}",
                       "email": ss.get("email") or None, "thumb": ss.get("thumb"), "owner": False,
                       "sections": shared.get(str(sid))})
    return people, pending, ss_ok


async def import_users(admin_id=None):
    """Hämtar alla Plex-konton som har tillgång till någon av servrarna (ägaren, vänner och hemanvändare) och lägger
    in dem på sidan. Befintliga konton får uppdaterat namn, e-post och bild; behörigheter på sidan rörs inte.
    Biblioteken som delats i Plex sparas så att de gäller direkt, även innan personen loggat in."""
    if not configured():
        raise PlexError("Plex-servern är inte konfigurerad (PLEX_URL och PLEX_TOKEN saknas).")
    conn = db.connect()
    keys_all = [r[0] for r in conn.execute("SELECT key FROM plex_sections")]
    merged, order, pending, ss_ok = {}, [], 0, True
    async with _client() as c:
        for srv in servers():
            own = [k for k in keys_all if (k.startswith(srv.prefix) if srv.prefix else ":" not in k)]
            try:
                ppl, pend, ok_ = await _import_server(c, srv, own)
            except Exception as e:  # noqa: BLE001
                if srv is PRIMARY:
                    raise
                log.warning("Import från %s misslyckades: %s", srv.name, e)
                ss_ok = False
                continue
            pending += pend
            ss_ok = ss_ok and ok_
            for p in ppl:
                m = merged.get(p["id"])
                if not m:
                    merged[p["id"]] = p
                    order.append(p["id"])
                    continue
                m["owner"] = m["owner"] or p["owner"]
                m["email"] = m["email"] or p["email"]
                m["thumb"] = m["thumb"] or p["thumb"]
                if p["sections"] is not None:
                    m["sections"] = (m["sections"] or []) + [k for k in p["sections"] if k not in (m["sections"] or [])]
    people = [merged[i] for i in order]
    added = updated = 0
    with conn:
        for p in people:
            row = conn.execute("SELECT id, server_token, server_token2 FROM users WHERE plex_id=?", (p["id"],)).fetchone()
            if row:
                conn.execute("UPDATE users SET username=?, email=COALESCE(?, email), thumb=COALESCE(?, thumb) WHERE id=?",
                             (p["name"], p["email"], p["thumb"], row["id"]))
                uid, updated = row["id"], updated + 1
                has_token = bool(row["server_token"] or row["server_token2"])
            else:
                cur = conn.execute("""INSERT INTO users(plex_id, username, email, thumb, is_admin, plex_owner, auth,
                    created_by, disabled) VALUES(?,?,?,?,?,?,'plex',?,0)""",
                                   (p["id"], p["name"], p["email"], p["thumb"], 1 if p["owner"] else 0,
                                    1 if p["owner"] else 0, admin_id))
                uid, added = cur.lastrowid, added + 1
                has_token = False
            # Bibliotek enligt Plex – bara för konton som inte loggat in (annars synkas de med personens egen token)
            if not has_token and p["sections"] is not None:
                conn.execute("DELETE FROM user_sections WHERE user_id=?", (uid,))
                conn.executemany("INSERT INTO user_sections(user_id, section_key) VALUES(?,?)",
                                 [(uid, k) for k in p["sections"]])
        # Plex-konton som inte längre finns hos Plex (tas inte bort – blir aktiva igen om de läggs till)
        if ss_ok:
            ids = [p["id"] for p in people]
            marks = ",".join("?" * len(ids))
            gone = conn.execute(f"""SELECT id, username FROM users WHERE auth='plex' AND COALESCE(plex_owner,0)=0
                                    AND plex_id IS NOT NULL AND COALESCE(plex_missing,0)=0 AND plex_id NOT IN ({marks})""",
                                ids).fetchall()
            for g in gone:
                log.info("Plex-konto %s finns inte längre hos Plex", g["username"])
            conn.execute(f"""UPDATE users SET plex_missing=CASE WHEN plex_id IN ({marks}) THEN 0 ELSE 1 END
                             WHERE auth='plex' AND COALESCE(plex_owner,0)=0 AND plex_id IS NOT NULL""", ids)
    db.set_meta("plex_users_import_at", str(int(time.time())))
    log.info("Plex-import: %d nya, %d uppdaterade konton, %d väntande inbjudningar", added, updated, pending)
    return {"added": added, "updated": updated, "total": len(people), "pending": pending}


async def import_users_if_stale(max_age, timeout=None):
    """Automatisk import av Plex-konton om det var längre än max_age sekunder sedan. Fel loggas bara."""
    if not configured():
        return None
    if time.time() - int(db.get_meta("plex_users_import_at") or 0) < max_age:
        return None
    try:
        coro = import_users()
        return await (asyncio.wait_for(coro, timeout) if timeout else coro)
    except Exception as e:  # noqa: BLE001
        log.info("Automatisk import av Plex-konton misslyckades: %s", e)
        return None


# ---------- Bibliotek och sett-historik ----------

async def _sections(c, srv, token):
    """Film- och seriebibliotek på srv som token har tillgång till: [{key (med prefix), raw, title, type, srv}]."""
    r = await c.get(f"{srv.url}/library/sections", headers=_headers(token))
    r.raise_for_status()
    return [{"key": srv.key(str(d["key"])), "raw": str(d["key"]), "title": d.get("title") or d["key"],
             "type": d.get("type"), "srv": srv}
            for d in r.json()["MediaContainer"].get("Directory", []) if d.get("type") in ("movie", "show")]


_LEGACY = re.compile(r"com\.plexapp\.agents\.(themoviedb|imdb|thetvdb|tvdb)://([^?/]+)")


def _ext_ids(item):
    """Plockar ut TMDB/IMDb/TVDB-id från både nya Plex-agenten (Guid-lista) och äldre agenter (guid-sträng)."""
    ids = {}
    for g in item.get("Guid", []) or []:
        gid = str(g.get("id", ""))
        for prefix, key in (("tmdb://", "tmdb"), ("imdb://", "imdb"), ("tvdb://", "tvdb")):
            if gid.startswith(prefix):
                ids.setdefault(key, gid[len(prefix):])
    m = _LEGACY.search(str(item.get("guid", "")))
    if m:
        key = {"themoviedb": "tmdb", "imdb": "imdb", "thetvdb": "tvdb", "tvdb": "tvdb"}[m.group(1)]
        ids.setdefault(key, m.group(2))
    if "tmdb" in ids:
        try:
            ids["tmdb"] = int(ids["tmdb"])
        except ValueError:
            ids.pop("tmdb")
    return ids


def _tmdb_id(item):
    return _ext_ids(item).get("tmdb")


async def _section_items(c, token, section):
    srv = section["srv"]
    plex_type = "1" if section["type"] == "movie" else "2"
    r = await c.get(f"{srv.url}/library/sections/{section['raw']}/all",
                    params={"type": plex_type, "includeGuids": "1"}, headers=_headers(token), timeout=180)
    r.raise_for_status()
    return [tag(srv, it) for it in r.json()["MediaContainer"].get("Metadata", []) or []]


async def _resolve_ids(raw):
    """Fyller i TMDB-id för Plex-objekt som bara har IMDb- eller TVDB-id (slås upp via TMDB)."""
    from . import tmdb_import
    if not tmdb_import.configured():
        return
    todo = [r for r in raw if not r["tmdb"] and (r["imdb"] or r["tvdb"])]
    if not todo:
        return
    t = tmdb_import.Tmdb()
    try:
        async def one(r):
            src, ext = ("imdb", r["imdb"]) if r["imdb"] else ("tvdb", r["tvdb"])
            tid, media = await tmdb_import.find_by_external(t, src, ext)
            want = "movie" if r["type"] == "movie" else "tv"
            if tid and media == want:
                r["tmdb"] = tid
        for start in range(0, len(todo), 100):
            await asyncio.gather(*(one(r) for r in todo[start:start + 100]))
    finally:
        await t.close()


async def _match_by_title(raw):
    """Plex-titlar utan något id alls (lokal agent, osäker matchning i Plex): kopplas på titel och år.
    Först mot titlarna på sidan, annars via en sökning i TMDB. Bara säkra träffar (samma titel, år ±1)."""
    from . import tmdb_import
    norm = tmdb_import._norm_title
    todo = [r for r in raw if not r["tmdb"] and r["title"] and r["title"] != "?"]
    if not todo:
        return 0
    conn = db.connect()
    found = 0

    def local(r):
        want_tv = r["type"] != "movie"
        rows = conn.execute(
            "SELECT id, title, original_title, year FROM movies WHERE (title=? COLLATE NOCASE OR original_title=? COLLATE NOCASE) "
            "AND (? IS NULL OR year BETWEEN ?-1 AND ?+1) AND (id > ?) = ?",
            (r["title"], r["title"], r["year"], r["year"], r["year"], db.TV_OFFSET, 1 if want_tv else 0)).fetchall()
        if len(rows) == 1:
            return rows[0]["id"] - db.TV_OFFSET if want_tv else rows[0]["id"]
        return None

    rest = []
    for r in todo:
        tid = local(r)
        if tid:
            r["tmdb"] = tid
            found += 1
        else:
            rest.append(r)
    if rest and tmdb_import.configured():
        t = tmdb_import.Tmdb()
        try:
            async def one(r):
                media = "movie" if r["type"] == "movie" else "tv"
                key = f"title:{media}:{norm(r['title'])}:{r['year'] or ''}"
                row = conn.execute("SELECT tmdb_id FROM tmdb_find WHERE ext_key=?", (key,)).fetchone()
                if row:
                    return row["tmdb_id"]
                params = {"query": r["title"], "include_adult": "false"}
                if r["year"]:
                    params["year" if media == "movie" else "first_air_date_year"] = r["year"]
                d = await t.get(f"/search/{media}", **params)
                tid = None
                for m in (d or {}).get("results", [])[:5]:
                    names = {norm(m.get(k)) for k in ("title", "original_title", "name", "original_name")}
                    y = (m.get("release_date") or m.get("first_air_date") or "")[:4]
                    if norm(r["title"]) in names and (not r["year"] or not y or abs(int(y) - int(r["year"])) <= 1):
                        tid = m["id"]
                        break
                conn.execute("INSERT OR REPLACE INTO tmdb_find(ext_key,tmdb_id,media) VALUES(?,?,?)", (key, tid, media))
                return tid
            for start in range(0, len(rest), 50):
                batch = rest[start:start + 50]
                for r, tid in zip(batch, await asyncio.gather(*(one(r) for r in batch), return_exceptions=True)):
                    if isinstance(tid, int) and tid:
                        r["tmdb"] = tid
                        found += 1
            conn.commit()
        finally:
            await t.close()
    if found:
        log.info("Plex: %d titlar utan id kopplades på titel och år", found)
    return found


async def sync_library():
    """Hämtar alla film- och seriebibliotek med innehåll (med admin-token) och kopplar dem till TMDB."""
    if not configured():
        return 0
    from . import tmdb_import
    sections, raw, failed = [], [], []
    async with _lan_client() as c:
        secs = []
        for srv in servers():
            try:
                await server_identity(srv)
                secs += await _sections(c, srv, srv.token)
            except Exception as e:  # noqa: BLE001
                if srv is PRIMARY:
                    raise
                log.warning("Bibliotekssynk: %s kunde inte nås: %s", srv.name, e)
                failed.append(srv.prefix)
                continue
            try:
                r = await c.get(f"{srv.url}/", headers=_headers(srv.token))
                fn = r.json()["MediaContainer"].get("friendlyName") if r.status_code == 200 else None
                if fn:
                    db.set_meta(srv.meta_key + "_name", str(fn)[:60])
            except Exception:  # noqa: BLE001
                pass
        for sec in secs:
            its = await _section_items(c, sec["srv"].token, sec)
            sections.append((sec["key"], sec["title"], sec["type"], len(its)))
            for it in its:
                ids = _ext_ids(it)
                raw.append({"section": sec["key"], "rk": str(it["ratingKey"]), "type": sec["type"],
                            "title": it.get("title") or "?", "year": it.get("year"), "thumb": it.get("thumb"),
                            "art": it.get("art"), "tmdb": ids.get("tmdb"), "imdb": ids.get("imdb"),
                            "tvdb": ids.get("tvdb"), "added": it.get("addedAt"), "episodes": it.get("leafCount"),
                            "seasons": it.get("childCount"), "summary": (it.get("summary") or "")[:500]})
    await _resolve_ids(raw)
    try:
        await _match_by_title(raw)
    except Exception as e:  # noqa: BLE001
        log.warning("Plex: matchning på titel misslyckades: %s", e)

    links = manual_links()

    # Lokalt id i movies-tabellen: filmer = TMDB-id, serier = TV_OFFSET + TMDB-id
    def local_id(r):
        if r["rk"] in links:
            return links[r["rk"]]
        if not r["tmdb"]:
            return None
        return r["tmdb"] if r["type"] == "movie" else db.TV_OFFSET + r["tmdb"]

    conn = db.connect()
    have = {row[0] for row in conn.execute("SELECT id FROM movies")}
    missing_movies = sorted({r["tmdb"] for r in raw if r["type"] == "movie" and r["tmdb"] and r["tmdb"] not in have})
    missing_tv = sorted({r["tmdb"] for r in raw if r["type"] == "show" and r["tmdb"]
                         and db.TV_OFFSET + r["tmdb"] not in have})
    if missing_movies or missing_tv:
        await tmdb_import.import_titles(missing_movies, missing_tv)

    library = {}
    for r in raw:
        lid = local_id(r)
        if lid and lid not in library:
            library[lid] = (lid, r["rk"], r["title"], r["year"], r["added"])
    keep = " OR ".join(["key LIKE 's2:%'"] if "s2:" in failed else []) or "0"
    keep_items = keep.replace("key", "section_key")
    with conn:
        # En server som inte gick att nå behåller sina bibliotek och titlar från förra synken
        conn.execute(f"DELETE FROM plex_sections WHERE NOT ({keep})")
        conn.executemany("INSERT OR REPLACE INTO plex_sections(key,title,type,item_count) VALUES(?,?,?,?)", sections)
        conn.execute(f"DELETE FROM plex_items WHERE NOT ({keep_items})")
        conn.executemany("""INSERT OR REPLACE INTO plex_items(section_key,rating_key,type,title,year,thumb,art,tmdb_id,
            imdb_id,tvdb_id,added_at,episodes,seasons,summary) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                         [(r["section"], r["rk"], r["type"], r["title"], r["year"], r["thumb"], r["art"], local_id(r),
                           r["imdb"], r["tvdb"], r["added"], r["episodes"], r["seasons"], r["summary"]) for r in raw])
        if failed:
            for r in conn.execute("SELECT tmdb_id, rating_key, title, year, added_at FROM plex_items "
                                  f"WHERE ({keep_items}) AND tmdb_id IS NOT NULL").fetchall():
                library.setdefault(r[0], tuple(r))
        conn.execute("DELETE FROM plex_library")
        conn.executemany("INSERT INTO plex_library(tmdb_id,rating_key,title,year,added_at) VALUES(?,?,?,?,?)",
                         list(library.values()))
        # Önskningar som nu finns i Plex markeras som tillgängliga
        conn.execute("UPDATE requests SET status='available' WHERE movie_id IN (SELECT tmdb_id FROM plex_library)")
    db.set_meta("plex_last_sync", int(time.time()))
    unmatched = sum(1 for r in raw if not r["tmdb"])
    log.info("Plex synkat: %d bibliotek, %d titlar, %d kopplade till TMDB, %d utan TMDB-koppling",
             len(sections), len(raw), len(raw) - unmatched, unmatched)
    return len(library)


async def sync_watched(user_id):
    """Sparar vilka bibliotek användaren ser och markerar filmer som setts i Plex som sedda."""
    if not configured():
        return 0
    conn = db.connect()
    u = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    toks = user_tokens(u, fallback=False) if u else {}
    if not toks:
        return 0
    seen, keys, progress = [], [], []
    kept = []          # servrar som inte svarade: behåll det som sparats tidigare
    # Plex-id -> lokalt film/serie-id (sätts av sync_library, som också löser IMDb/TVDB-id)
    local_ids = {r["rating_key"]: r["tmdb_id"] for r in
                 conn.execute("SELECT rating_key, tmdb_id FROM plex_items WHERE tmdb_id IS NOT NULL")}
    async with _lan_client() as c:
        secs = []
        for srv in servers():
            t = toks.get(srv.prefix)
            if not t:
                continue
            try:
                secs += [(x, t) for x in await _sections(c, srv, t)]
            except httpx.HTTPError as e:
                log.info("Sett-historik för användare %s: %s svarade inte: %s", user_id, srv.name, e)
                kept.append(srv.prefix)
        if kept and not secs:
            raise PlexError("Plex-servern svarade inte.")
        for sec, t in secs:
            keys.append(sec["key"])
            for it in await _section_items(c, t, sec):
                rk = str(it["ratingKey"])
                lid = local_ids.get(rk)
                if sec["type"] == "movie":
                    if (it.get("viewCount") or 0) > 0:
                        progress.append((user_id, rk, 1, 1))
                        if lid:
                            seen.append(lid)
                elif (it.get("viewedLeafCount") or 0) > 0:
                    progress.append((user_id, rk, it.get("viewedLeafCount"), it.get("leafCount")))
                    if lid and it.get("leafCount") and it["viewedLeafCount"] >= it["leafCount"]:
                        seen.append(lid)
    def kept_sql(col):
        conds = [f"{col} LIKE 's2:%'" if p == "s2:" else f"{col} NOT LIKE 's2:%'" for p in kept]
        return f" AND NOT ({' OR '.join(conds)})" if conds else ""
    with conn:
        conn.execute("DELETE FROM user_plex_watched WHERE user_id=?" + kept_sql("rating_key"), (user_id,))
        conn.executemany("INSERT OR REPLACE INTO user_plex_watched(user_id,rating_key,viewed,total) VALUES(?,?,?,?)",
                         progress)
        conn.execute("DELETE FROM user_sections WHERE user_id=?" + kept_sql("section_key"), (user_id,))
        conn.executemany("INSERT INTO user_sections(user_id,section_key) VALUES(?,?)", [(user_id, k) for k in keys])
        if not kept:
            conn.execute("DELETE FROM watched WHERE user_id=? AND source='plex'", (user_id,))
        conn.executemany("INSERT OR IGNORE INTO watched(user_id,movie_id,source) VALUES(?,?,'plex')",
                         [(user_id, t) for t in set(seen)])
    log.info("Användare %s: %d bibliotek, %d sedda filmer", user_id, len(keys), len(set(seen)))
    return len(seen)


async def item_details(rating_key, token):
    """Detaljer om en film/serie från Plex-servern, med användarens egen token (sett-status per person).
    rating_key kan ha serverprefix; token: se tok()."""
    srv, raw = split(rating_key)
    token = tok(srv, token)
    if not srv or not token:
        raise PlexError("Du har inte tillgång till den här titeln.")
    async with _lan_client() as c:
        r = await c.get(f"{srv.url}/library/metadata/{raw}", headers=_headers(token))
        if r.status_code in (401, 403):
            raise PlexError("Du har inte tillgång till den här titeln.")
        if r.status_code == 404:
            raise PlexError("Titeln finns inte längre i Plex. Tryck på Synka nu under Plex → Alla bibliotek.")
        r.raise_for_status()
        meta = (r.json()["MediaContainer"].get("Metadata") or [None])[0]
        if not meta:
            raise PlexError("Titeln finns inte längre i Plex.")
        seasons = []
        if meta.get("type") == "show":
            r = await c.get(f"{srv.url}/library/metadata/{raw}/children", headers=_headers(token))
            if r.status_code == 200:
                seasons = [tag(srv, x) for x in r.json()["MediaContainer"].get("Metadata", []) or []]
    return tag(srv, meta), seasons


async def local_id_for(meta):
    """Lokalt id (film = TMDB-id, serie = TV_OFFSET + TMDB-id) för en Plex-titel. Hämtar in den från TMDB vid behov."""
    from . import tmdb_import
    ids = _ext_ids(meta)
    kind = "tv" if meta.get("type") == "show" else "movie"
    tid = ids.get("tmdb")
    if not tid and tmdb_import.configured() and (ids.get("imdb") or ids.get("tvdb")):
        t = tmdb_import.Tmdb()
        try:
            src, ext = ("imdb", ids["imdb"]) if ids.get("imdb") else ("tvdb", ids["tvdb"])
            found, media = await tmdb_import.find_by_external(t, src, ext)
            if found and media == kind:
                tid = found
        finally:
            await t.close()
    if not tid:
        return None
    lid = db.TV_OFFSET + tid if kind == "tv" else tid
    conn = db.connect()
    if not conn.execute("SELECT 1 FROM movies WHERE id=?", (lid,)).fetchone() and tmdb_import.configured():
        t = tmdb_import.Tmdb()
        try:
            if kind == "tv":
                await tmdb_import.import_tv_ids(t, [tid], conn)
            else:
                await tmdb_import.import_ids(t, [tid], conn)
        finally:
            await t.close()
    return lid


async def sync_recent(limit=100, types=None):
    """Snabbsynk: lägger in det senast tillagda i Plex (filmer och serier) utan att vänta på bibliotekssynken.
    types: begränsa till biblioteken av en viss sort ({"movie"}, {"show"}); None = alla."""
    if not configured():
        return 0
    added = 0
    conn = db.connect()
    links = manual_links()
    async with _lan_client() as c:
        secs = []
        for srv in servers():
            try:
                await server_identity(srv)
                secs += await _sections(c, srv, srv.token)
            except Exception as e:  # noqa: BLE001
                if srv is PRIMARY:
                    raise
                log.info("Snabbsynk: %s kunde inte nås: %s", srv.name, e)
        for sec in secs:
            if types and sec["type"] not in types:
                continue
            srv = sec["srv"]
            # Serier sorteras på senast tillagda avsnitt, så nya avsnitt i en befintlig serie också kommer med
            sort = "addedAt:desc" if sec["type"] == "movie" else "episode.addedAt:desc"
            r = await c.get(f"{srv.url}/library/sections/{sec['raw']}/all", headers=_headers(srv.token),
                            params={"type": "1" if sec["type"] == "movie" else "2", "sort": sort,
                                    "includeGuids": "1", "X-Plex-Container-Start": "0",
                                    "X-Plex-Container-Size": str(limit)}, timeout=60)
            if r.status_code != 200:
                continue
            for it in r.json()["MediaContainer"].get("Metadata", []) or []:
                tag(srv, it)
                rk = str(it["ratingKey"])
                known = conn.execute("SELECT tmdb_id FROM plex_items WHERE rating_key=?", (rk,)).fetchone()
                if known and (known["tmdb_id"] or not _ext_ids(it)) and rk not in links:
                    continue   # redan inlagd (eller saknar id helt, t.ex. hemmafilmer)
                if rk in links:
                    lid = links[rk]
                else:
                    try:
                        lid = await local_id_for(it)
                    except Exception as e:  # noqa: BLE001
                        log.info("Snabbsynk: kunde inte koppla %s: %s", it.get("title"), e)
                        lid = None
                ids = _ext_ids(it)
                conn.execute("""INSERT OR REPLACE INTO plex_items(section_key,rating_key,type,title,year,thumb,art,tmdb_id,
                    imdb_id,tvdb_id,added_at,episodes,seasons,summary) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                             (sec["key"], rk, sec["type"], it.get("title") or "?", it.get("year"), it.get("thumb"),
                              it.get("art"), lid, ids.get("imdb"), ids.get("tvdb"), it.get("addedAt"),
                              it.get("leafCount"), it.get("childCount"), (it.get("summary") or "")[:500]))
                if lid:
                    conn.execute("INSERT OR IGNORE INTO plex_library(tmdb_id,rating_key,title,year,added_at) VALUES(?,?,?,?,?)",
                                 (lid, rk, it.get("title"), it.get("year"), it.get("addedAt")))
                    conn.execute("UPDATE requests SET status='available' WHERE movie_id=?", (lid,))
                added += 1
            conn.commit()
    log.info("Snabbsynk av senaste: %d nya titlar", added)
    return added


async def latest(token, section_keys, kind, limit=30, year=None):
    """Senast tillagda i Plex. kind = "movies" (filmer, ev. bara ett visst år) eller "episodes" (avsnitt).
    Hämtas med användarens egen token så att sett-status och behörighet blir rätt."""
    out = []
    async with _lan_client() as c:
        secs = []
        for srv in servers():
            t = tok(srv, token)
            if not t or not any((k.startswith("s2:") if srv.prefix else not k.startswith("s2:")) for k in section_keys):
                continue
            try:
                secs += [(x, t) for x in await _sections(c, srv, t)]
            except httpx.HTTPError as e:
                if srv is PRIMARY:
                    raise
                log.info("Senaste: %s kunde inte nås: %s", srv.name, e)
        for sec, t in secs:
            if sec["key"] not in section_keys:
                continue
            if kind == "movies" and sec["type"] != "movie":
                continue
            if kind == "episodes" and sec["type"] != "show":
                continue
            params = {"type": "1" if kind == "movies" else "4", "sort": "addedAt:desc", "includeGuids": "1",
                      "X-Plex-Container-Start": "0", "X-Plex-Container-Size": str(limit)}
            if kind == "movies" and year:
                params["year"] = str(year)
            r = await c.get(f"{sec['srv'].url}/library/sections/{sec['raw']}/all", params=params,
                            headers=_headers(t), timeout=60)
            if r.status_code != 200:
                continue
            for it in r.json()["MediaContainer"].get("Metadata", []) or []:
                tag(sec["srv"], it)
                if kind == "movies" and year and it.get("year") and int(it["year"]) != int(year):
                    continue
                it["_section"] = sec["title"]
                out.append(it)
    out.sort(key=lambda i: i.get("addedAt") or 0, reverse=True)
    return out[:limit]


async def section_query(token, key, path="all", params=None, limit=40):
    """Rå lista ur ett bibliotek: /library/sections/{key}/{path} (t.ex. "all" med sortering, eller "onDeck")."""
    q = {"includeGuids": "1", "X-Plex-Container-Start": "0", "X-Plex-Container-Size": str(limit), **(params or {})}
    srv, raw = split(key)
    token = tok(srv, token)
    if not srv or not token:
        return []
    async with _lan_client() as c:
        r = await c.get(f"{srv.url}/library/sections/{raw}/{path}", params=q, headers=_headers(token), timeout=60)
        if r.status_code != 200:
            return []
        return [tag(srv, it) for it in r.json()["MediaContainer"].get("Metadata", []) or []]


async def thumb(path, width=300, height=450):
    """Hämtar en (förminskad) bild från Plex-servern (sökvägen kan ha serverprefix)."""
    srv, path = split(path)
    if not srv:
        return 404, "text/plain", b""
    async with _lan_client() as c:
        r = await c.get(f"{srv.url}/photo/:/transcode",
                        params={"width": width, "height": height, "minSize": 1, "upscale": 1, "url": path},
                        headers=_headers(srv.token))
        if r.status_code != 200:
            r = await c.get(f"{srv.url}{path}", headers=_headers(srv.token))
        return r.status_code, r.headers.get("content-type", "image/jpeg"), r.content


# Status för pågående synk (läses av /api/local/plex/sync-status; synken körs i en egen tråd)
SYNC_STATE = {"running": False, "started": None, "error": None}


async def sync_users():
    """Kontroll av serveråtkomst, sett-historik och biblioteksbehörighet för alla användare."""
    for row in db.connect().execute("SELECT * FROM users WHERE (server_token IS NOT NULL OR server_token2 IS NOT NULL) AND COALESCE(disabled,0)=0").fetchall():
        uid = row["id"]
        try:
            if not await reverify_user(row):
                continue
        except Exception as e:  # noqa: BLE001
            log.info("Kontroll av åtkomst för %s misslyckades: %s", uid, e)
        try:
            await sync_watched(uid)
        except Exception as e:  # noqa: BLE001
            log.warning("Plex-synk av sett-historik för %s misslyckades: %s", uid, e)


async def sync_all(claimed=False):
    """Full synk: Seerr-status, biblioteken och sett-historik (används av "Synka nu").
    claimed=True när anroparen redan har markerat synken som pågående."""
    if SYNC_STATE["running"] and not claimed:
        return
    SYNC_STATE.update(running=True, started=int(time.time()), error=None)
    try:
        try:
            await sync_requests()
        except Exception as e:  # noqa: BLE001
            log.warning("Seerr-synk misslyckades: %s", e)
        try:
            await sync_library()
        except Exception as e:  # noqa: BLE001
            SYNC_STATE["error"] = str(e)
            log.warning("Plex-synk av bibliotek misslyckades: %s", e)
        await sync_users()
        await _sync_history()
    finally:
        SYNC_STATE["running"] = False


async def _sync_history():
    """Tittarhistorik till statistiken (fel här får aldrig stoppa övrig synk)."""
    try:
        from . import stats
        await stats.sync_history()
    except Exception as e:  # noqa: BLE001
        log.warning("Synk av tittarhistorik misslyckades: %s", e)


def _local_now():
    try:
        from zoneinfo import ZoneInfo
        import datetime
        return datetime.datetime.now(ZoneInfo(config.TZ))
    except Exception:  # noqa: BLE001
        import datetime
        return datetime.datetime.now()


async def nightly_check(force=False):
    """En gång per natt (från NIGHTLY_HOUR lokal tid): hämta nya Plex-konton, markera konton som inte längre
    finns hos Plex och kontrollera åtkomsten för alla som loggat in."""
    now = _local_now()
    today = now.strftime("%Y-%m-%d")
    if not force and (now.hour < config.NIGHTLY_HOUR or db.get_meta("plex_nightly_date") == today):
        return None
    db.set_meta("plex_nightly_date", today)
    log.info("Nattlig kontroll av Plex-konton")
    res = None
    before = {r["id"] for r in db.connect().execute("SELECT id FROM users WHERE COALESCE(plex_missing,0)=1")}
    lost_before = {r["id"] for r in db.connect().execute("SELECT id FROM users WHERE auth='plex' AND COALESCE(disabled,0)=1")}
    try:
        res = await import_users()
    except Exception as e:  # noqa: BLE001
        log.warning("Nattlig import av Plex-konton misslyckades: %s", e)
        res = {"error": str(e)}
    try:
        await sync_users()
    except Exception as e:  # noqa: BLE001
        log.warning("Nattlig kontroll av åtkomst misslyckades: %s", e)
    db.set_meta("plex_nightly_at", str(int(time.time())))
    conn = db.connect()
    missing = conn.execute("SELECT id, username FROM users WHERE COALESCE(plex_missing,0)=1").fetchall()
    lost = conn.execute("SELECT id, username FROM users WHERE auth='plex' AND COALESCE(disabled,0)=1").fetchall()
    res = dict(res or {})
    res["missing"] = [r["username"] for r in missing]
    res["missing_new"] = [r["username"] for r in missing if r["id"] not in before]
    res["no_access"] = [r["username"] for r in lost]
    res["no_access_new"] = [r["username"] for r in lost if r["id"] not in lost_before]
    return res


async def sync_loop():
    """Biblioteken var PLEX_LIBRARY_SYNC_HOURS (standard 12 h), sett-historik och Seerr var PLEX_SYNC_MINUTES."""
    await asyncio.sleep(5)
    while True:
        last = int(db.get_meta("plex_last_sync") or 0)
        if time.time() - last >= config.PLEX_LIBRARY_SYNC_HOURS * 3600:
            log.info("Schemalagd synk av Plex-bibliotek (var %g:e timme)", config.PLEX_LIBRARY_SYNC_HOURS)
            await sync_all()
        elif not SYNC_STATE["running"]:
            try:
                await sync_requests()
            except Exception as e:  # noqa: BLE001
                log.warning("Seerr-synk misslyckades: %s", e)
            await sync_users()
            await _sync_history()
        await nightly_check()
        await asyncio.sleep(max(5, config.PLEX_SYNC_MINUTES) * 60)


# ---------- Manuell koppling och tvingad genomsökning (admin) ----------

def manual_links():
    return {r["rating_key"]: r["tmdb_id"] for r in db.connect().execute("SELECT rating_key, tmdb_id FROM plex_links")}


async def search_library(query, kind=None, limit=25):
    """Sök titlar i Plex-biblioteken (med admin-token). kind: "movie"/"show"/None. [{rating_key, title, year, library, ...}]"""
    out = []
    q = (query or "").strip()
    if not (q and configured()):
        return out
    conn = db.connect()
    async with _lan_client() as c:
        secs = []
        for srv in servers():
            try:
                secs += await _sections(c, srv, srv.token)
            except httpx.HTTPError as e:
                if srv is PRIMARY:
                    raise
                log.info("Sökning: %s kunde inte nås: %s", srv.name, e)
        for sec in secs:
            if kind and sec["type"] != kind:
                continue
            srv = sec["srv"]
            r = await c.get(f"{srv.url}/library/sections/{sec['raw']}/all", headers=_headers(srv.token),
                            params={"type": "1" if sec["type"] == "movie" else "2", "title": q, "includeGuids": "1",
                                    "X-Plex-Container-Start": "0", "X-Plex-Container-Size": str(limit)}, timeout=30)
            if r.status_code != 200:
                continue
            for it in r.json()["MediaContainer"].get("Metadata", []) or []:
                tag(srv, it)
                rk = str(it["ratingKey"])
                row = conn.execute("SELECT tmdb_id FROM plex_items WHERE rating_key=?", (rk,)).fetchone()
                out.append({"rating_key": rk, "title": it.get("title"), "year": it.get("year"),
                            "type": sec["type"], "library": sec["title"], "section_key": sec["key"],
                            "thumb": bool(it.get("thumb")), "episodes": it.get("leafCount"),
                            "seasons": it.get("childCount"), "linked_to": row["tmdb_id"] if row else None})
    return out[:limit]


_URL_KEY = re.compile(r"/library/metadata/(\d+)")
_URL_SRV = re.compile(r"/server/([A-Za-z0-9]{6,64})")


async def item_from_url(text):
    """Admin klistrade in en länk från Plex (t.ex. .../details?key=/library/metadata/123). -> en sökträff eller None.
    Servern väljs efter id:t i länken; utan id gäller huvudservern."""
    from urllib.parse import unquote
    t = unquote(unquote(str(text or "")))
    m = _URL_KEY.search(t)
    if not m:
        return None
    ms = _URL_SRV.search(t)
    srv = PRIMARY
    if ms:
        mid = ms.group(1).lower()
        srv = next((x for x, i in await _identities() if str(i).lower() == mid), None)
        if not srv:
            raise ValueError("Länken pekar på en Plex-server som sidan inte är kopplad till.")
    if not (srv.url and srv.token):
        return None
    async with _lan_client() as c:
        r = await c.get(f"{srv.url}/library/metadata/{m.group(1)}", headers=_headers(srv.token), timeout=30)
    if r.status_code != 200:
        raise ValueError("Titeln i länken finns inte i Plex.")
    it = (r.json()["MediaContainer"].get("Metadata") or [None])[0]
    if not it:
        raise ValueError("Titeln i länken finns inte i Plex.")
    tag(srv, it)
    rk = str(it["ratingKey"])
    conn = db.connect()
    row = conn.execute("SELECT tmdb_id, section_key FROM plex_items WHERE rating_key=?", (rk,)).fetchone()
    lib = it.get("librarySectionTitle")
    if not lib and row:
        s = conn.execute("SELECT title FROM plex_sections WHERE key=?", (row["section_key"],)).fetchone()
        lib = s["title"] if s else None
    return {"rating_key": rk, "title": it.get("title"), "year": it.get("year"), "type": it.get("type"),
            "library": lib or "Plex", "section_key": str(it.get("librarySectionID") or ""),
            "thumb": bool(it.get("thumb")), "episodes": it.get("leafCount"), "seasons": it.get("childCount"),
            "linked_to": row["tmdb_id"] if row else None}


async def link_item(rating_key, lid, allow_cross=False):
    """Koppla en Plex-titel till en titel på sidan (lokalt id). Gäller även efter kommande synkar."""
    rk = str(rating_key)
    srv, raw = split(rk)
    if not srv:
        raise ValueError("Titeln finns inte i Plex.")
    async with _lan_client() as c:
        r = await c.get(f"{srv.url}/library/metadata/{raw}", headers=_headers(srv.token), timeout=30)
        if r.status_code != 200:
            raise ValueError("Titeln finns inte i Plex.")
        it = (r.json()["MediaContainer"].get("Metadata") or [None])[0]
    if not it:
        raise ValueError("Titeln finns inte i Plex.")
    tag(srv, it)
    typ = it.get("type")
    # allow_cross: admin har medvetet valt t.ex. en film i Plex som är en (mini)serie hos TMDB
    if typ not in ("movie", "show") or (not allow_cross and (typ == "show") != (lid >= db.TV_OFFSET)):
        raise ValueError("Fel sorts titel: en film måste kopplas till en film och en serie till en serie.")
    sec = str(it.get("librarySectionID") or "")
    ids = _ext_ids(it)
    now = int(time.time())
    conn = db.connect()
    with conn:
        conn.execute("INSERT OR REPLACE INTO plex_links(rating_key, tmdb_id, created_at) VALUES(?,?,?)", (rk, lid, now))
        conn.execute("DELETE FROM plex_items WHERE rating_key=?", (rk,))
        conn.execute("""INSERT OR REPLACE INTO plex_items(section_key,rating_key,type,title,year,thumb,art,tmdb_id,
            imdb_id,tvdb_id,added_at,episodes,seasons,summary) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                     (sec, rk, typ, it.get("title") or "?", it.get("year"), it.get("thumb"), it.get("art"), lid,
                      ids.get("imdb"), ids.get("tvdb"), it.get("addedAt"), it.get("leafCount"), it.get("childCount"),
                      (it.get("summary") or "")[:500]))
        conn.execute("DELETE FROM plex_library WHERE rating_key=?", (rk,))
        conn.execute("INSERT OR REPLACE INTO plex_library(tmdb_id,rating_key,title,year,added_at) VALUES(?,?,?,?,?)",
                     (lid, rk, it.get("title"), it.get("year"), it.get("addedAt")))
        conn.execute("UPDATE requests SET status='available' WHERE movie_id=?", (lid,))
    if lid in _watch:
        _watch[lid]["since"] = time.time() - WATCH_MAX - 1
    return {"rating_key": rk, "title": it.get("title"), "year": it.get("year")}


async def admin_item_info(rating_key):
    """Admin (Plex-matchning): det Plex vet om en titel, så att man kan se vilken film det är.
    Bara filnamnet visas, aldrig sökvägen."""
    srv, raw = split(str(rating_key))
    if not srv:
        raise ValueError("Titeln finns inte i Plex.")
    async with _lan_client() as c:
        r = await c.get(f"{srv.url}/library/metadata/{raw}", headers=_headers(srv.token), timeout=30)
    if r.status_code != 200:
        raise ValueError("Titeln finns inte i Plex.")
    it = (r.json()["MediaContainer"].get("Metadata") or [None])[0]
    if not it:
        raise ValueError("Titeln finns inte i Plex.")
    tags = lambda k, n=6: [t.get("tag") for t in (it.get(k) or [])[:n] if t.get("tag")]
    media = (it.get("Media") or [{}])[0]
    part = (media.get("Part") or [{}])[0]
    fname = os.path.basename(str(part.get("file") or "").replace("\\", "/")) or None
    ids = _ext_ids(it)
    return {"title": it.get("title"), "original_title": it.get("originalTitle"), "year": it.get("year"),
            "summary": it.get("summary"), "tagline": it.get("tagline"), "studio": it.get("studio"),
            "runtime": round(it["duration"] / 60000) if it.get("duration") else None,
            "rating": it.get("audienceRating") or it.get("rating"), "content_rating": it.get("contentRating"),
            "genres": tags("Genre"), "directors": tags("Director", 3), "cast": tags("Role", 6), "countries": tags("Country", 3),
            "seasons": it.get("childCount"), "episodes": it.get("leafCount"),
            "file": fname, "resolution": media.get("videoResolution"),
            "ids": {k: str(v) for k, v in ids.items()}, "matched": bool(ids)}


async def scan_now(movie_id, media_type):
    """Admin: tvinga en genomsökning av rätt sorts bibliotek nu och börja bevaka titeln en timme till."""
    typ = "show" if media_type == "tv" else "movie"
    await _scan_sections({typ})
    _watch[movie_id] = {"type": typ, "since": time.time(), "scanned": True}
    await asyncio.sleep(20)                 # en kort stund för Plex att läsa in nya filer
    await sync_recent(limit=60, types={typ})
    return bool(db.connect().execute("SELECT 1 FROM plex_library WHERE tmdb_id=?", (movie_id,)).fetchone())


# ---------- Bevakning av "Snart i Plex" ----------
# När en önskan är klar och sparad men ännu inte syns i Plex-biblioteket letar sidan i rätt sorts bibliotek
# (film- eller seriebiblioteken) var 5:e minut, i högst en timme per titel.

WATCH_EVERY = 300
WATCH_MAX = 3600
_watch = {}          # movie_id -> {"type": "movie"/"show", "since": tid, "scanned": bool}
_watch_wake = threading.Event()


def watch_for(movie_id, media_type):
    """Börja bevaka en titel. Returnerar True medan bevakningen pågår (högst WATCH_MAX sekunder)."""
    now = time.time()
    w = _watch.get(movie_id)
    if w is None:
        _watch[movie_id] = {"type": "show" if media_type == "tv" else "movie", "since": now, "scanned": False}
        _watch_wake.set()
        return True
    return now - w["since"] < WATCH_MAX


def watching(movie_id):
    w = _watch.get(movie_id)
    return bool(w) and time.time() - w["since"] < WATCH_MAX


async def _scan_sections(types):
    """Be Plex söka igenom biblioteken av rätt sort (som en manuell 'Sök igenom biblioteksfiler')."""
    async with _lan_client() as c:
        for srv in servers():
            try:
                secs = await _sections(c, srv, srv.token)
            except httpx.HTTPError as e:
                log.info("Genomsökning: %s kunde inte nås: %s", srv.name, e)
                continue
            for sec in secs:
                if sec["type"] not in types:
                    continue
                try:
                    await c.get(f"{srv.url}/library/sections/{sec['raw']}/refresh",
                                headers=_headers(srv.token), timeout=20)
                except httpx.HTTPError as e:
                    log.info("Kunde inte starta genomsökning av %s: %s", sec["title"], e)


async def watch_loop():
    while True:
        _watch_wake.clear()
        now = time.time()
        active = {k: w for k, w in list(_watch.items()) if now - w["since"] < WATCH_MAX}
        if active and configured():
            types = {w["type"] for w in active.values()}
            fresh = {w["type"] for w in active.values() if not w["scanned"]}
            try:
                if fresh:
                    await _scan_sections(fresh)
                    for w in active.values():
                        w["scanned"] = True
                    await asyncio.sleep(60)      # ge Plex en stund att läsa in filerna
                await sync_recent(limit=60, types=types)
                conn = db.connect()
                found = [k for k in active if conn.execute(
                    "SELECT 1 FROM plex_library WHERE tmdb_id=?", (k,)).fetchone()]
                for k in found:
                    _watch[k]["since"] = now - WATCH_MAX - 1   # klar: bevaka inte mer
                if found:
                    log.info("Bevakning: %d titel(er) finns nu i Plex", len(found))
                    from . import requests_view
                    requests_view.invalidate()
            except Exception as e:  # noqa: BLE001
                log.info("Bevakning av Plex misslyckades: %s", e)
        # Glöm titlar som bevakats färdigt för länge sedan (så minnet inte växer)
        for k, w in list(_watch.items()):
            if now - w["since"] > 86400:
                _watch.pop(k, None)
        await asyncio.to_thread(_watch_wake.wait, WATCH_EVERY)


# ---------- Önskningar ----------

# ---------- Plex-watchlist (via användarens eget Plex-konto) ----------

def _guid_ids(meta):
    ids = set()
    for g in meta.get("Guid", []) or []:
        ids.add(str(g.get("id", "")))
    return ids


async def _discover_match(c, token, title, year, tmdb_id, is_tv):
    """Hittar titeln i Plex Discover och returnerar Plex ratingKey. Verifierar mot TMDB-id när det går."""
    r = await c.get(f"{config.PLEX_DISCOVER_URL}/library/search", headers=_headers(token), params={
        "query": title, "limit": 15, "searchTypes": "tv" if is_tv else "movies",
        "searchProviders": "discover", "includeMetadata": 1, "includeGuids": 1})
    r.raise_for_status()
    cands = []
    for group in r.json().get("MediaContainer", {}).get("SearchResults", []) or []:
        for res in group.get("SearchResult", []) or []:
            m = res.get("Metadata") or {}
            if m.get("type") == ("show" if is_tv else "movie") and m.get("ratingKey"):
                cands.append(m)
    want = f"tmdb://{tmdb_id}"
    # 1) Guid finns redan i sökträffen
    for m in cands:
        if want in _guid_ids(m):
            return m["ratingKey"]
    # 2) Hämta detaljer för de närmaste träffarna och jämför TMDB-id
    near = [m for m in cands if not year or not m.get("year") or abs(int(m["year"]) - int(year)) <= 1][:4]
    for m in near:
        for base in (config.PLEX_METADATA_URL, config.PLEX_DISCOVER_URL):
            try:
                d = await c.get(f"{base}/library/metadata/{m['ratingKey']}", headers=_headers(token),
                                params={"includeGuids": 1})
            except httpx.HTTPError:
                continue
            if d.status_code == 200:
                md = (d.json().get("MediaContainer", {}).get("Metadata") or [{}])[0]
                if want in _guid_ids(md):
                    return m["ratingKey"]
                break
    # 3) Exakt titel + år som reserv
    exact = [m for m in near if (m.get("title") or "").strip().lower() == title.strip().lower()]
    return exact[0]["ratingKey"] if len(exact) == 1 else None


async def add_to_watchlist(user_row, movie_row):
    """Lägger titeln på användarens Plex-watchlist. Returnerar (status, detalj)."""
    token = crypt.unseal(user_row["plex_token"])
    if not token:
        return "failed", "Logga in med Plex igen så att din watchlist kan uppdateras."
    is_tv = (movie_row["media_type"] or "movie") == "tv"
    tmdb_id = movie_row["id"] - db.TV_OFFSET if is_tv else movie_row["id"]
    async with _client() as c:
        rk = await _discover_match(c, token, movie_row["title"], movie_row["year"], tmdb_id, is_tv)
        if not rk:
            return "failed", "Hittade inte titeln i Plex. Lägg till den på watchlist direkt i Plex."
        last = None
        for base in (config.PLEX_DISCOVER_URL, config.PLEX_METADATA_URL):
            r = await c.put(f"{base}/actions/addToWatchlist", params={"ratingKey": rk}, headers=_headers(token))
            if r.status_code in (200, 204):
                return "watchlist", "Lagd på din Plex-watchlist"
            if r.status_code == 401:
                return "failed", "Plex nekade – logga in med Plex igen."
            last = r.status_code
        return "failed", f"Plex svarade {last} när titeln skulle läggas på watchlist."


async def remove_from_watchlist(user_row, movie_row):
    """Tar bort titeln från användarens Plex-watchlist (annars kan Seerr skapa önskan igen). True om det gick."""
    token = crypt.unseal(user_row["plex_token"]) if user_row and "plex_token" in user_row.keys() else None
    if not token:
        return False
    is_tv = (movie_row["media_type"] or "movie") == "tv"
    tmdb_id = movie_row["id"] - db.TV_OFFSET if is_tv else movie_row["id"]
    async with _client() as c:
        rk = await _discover_match(c, token, movie_row["title"], movie_row["year"], tmdb_id, is_tv)
        if not rk:
            return False
        for base in (config.PLEX_DISCOVER_URL, config.PLEX_METADATA_URL):
            r = await c.put(f"{base}/actions/removeFromWatchlist", params={"ratingKey": rk}, headers=_headers(token))
            if r.status_code in (200, 204):
                return True
    return False


# ---------- Seerr (seerr.dev, även Overseerr/Jellyseerr) ----------

SEERR_REQUEST_STATUS = {1: "pending", 2: "sent", 3: "declined", 4: "failed", 5: "available"}
SEERR_MEDIA_AVAILABLE = (4, 5)   # 4 = delvis tillgänglig, 5 = tillgänglig
_seerr_users = {"at": 0, "list": None}


def _seerr_headers(seerr_user=None):
    h = {"X-Api-Key": config.SEERR_API_KEY, "Accept": "application/json"}
    if seerr_user:
        h["X-Api-User"] = str(seerr_user)   # önskan registreras på rätt person i Seerr
    return h


async def _load_seerr_users(c):
    users, skip = [], 0
    while True:
        r = await c.get(f"{config.SEERR_URL}/api/v1/user", params={"take": 100, "skip": skip},
                        headers=_seerr_headers())
        r.raise_for_status()
        d = r.json()
        users += d.get("results", [])
        skip += 100
        if skip >= (d.get("pageInfo") or {}).get("results", 0):
            break
    _seerr_users.update(at=time.time(), list=users)
    return users


def _match_seerr_user(users, user_row):
    """Matchar en inloggad användare mot Seerr: Plex-id, sedan e-post, sedan Plex-användarnamn."""
    plex_id = user_row["plex_id"]
    email = (user_row["email"] or "").strip().lower()
    name = (user_row["username"] or "").strip().lower()
    for u in users:
        if plex_id and u.get("plexId") and int(u["plexId"]) == int(plex_id):
            return u["id"]
    for u in users:
        if email and (u.get("email") or "").strip().lower() == email:
            return u["id"]
    for u in users:
        if name and (u.get("plexUsername") or "").strip().lower() == name:
            return u["id"]
    return None


async def seerr_user_id(c, user_row):
    """Seerr-användarens id för den inloggade Plex-användaren. Hämtar om listan direkt om personen saknas."""
    if not user_row:
        return None
    users = _seerr_users.get("list")
    if users is None or time.time() - _seerr_users["at"] > 600:
        users = await _load_seerr_users(c)
    sid = _match_seerr_user(users, user_row)
    if sid is None and time.time() - _seerr_users["at"] > 5:
        # Personen kan ha importerats i Seerr nyss – hämta listan igen
        sid = _match_seerr_user(await _load_seerr_users(c), user_row)
    return sid


def _match_shared(users, name):
    n = (name or "").strip().lower()
    for key in ("username", "plexUsername", "email", "displayName"):
        for u in users:
            if n and (u.get(key) or "").strip().lower() == n:
                return u["id"]
    return None


async def shared_seerr_id(c):
    """Seerr-id för den gemensamma användaren (SEERR_REQUEST_USER), eller None om den inte finns i Seerr."""
    name = config.shared_seerr_user()
    if not name:
        return None
    users = _seerr_users.get("list")
    if users is None or time.time() - _seerr_users["at"] > 600:
        users = await _load_seerr_users(c)
    sid = _match_shared(users, name)
    if sid is None and time.time() - _seerr_users["at"] > 5:
        sid = _match_shared(await _load_seerr_users(c), name)
    return sid


def _seerr_detail(status):
    return {"pending": "Väntar på godkännande i Seerr", "sent": "Godkänd i Seerr – laddas ner",
            "declined": "Nekad i Seerr", "available": "Tillgänglig", "failed": "Misslyckades i Seerr"}.get(status, "")


async def seerr_status(c, media_type, tmdb_id, seerr_id=None, plex_id=None):
    """Läser status för en titel i Seerr. Returnerar (status, seerr_request_id) eller (None, None)."""
    r = await c.get(f"{config.SEERR_URL}/api/v1/{'tv' if media_type == 'tv' else 'movie'}/{tmdb_id}",
                    headers=_seerr_headers())
    if r.status_code != 200:
        return None, None
    info = r.json().get("mediaInfo") or {}
    if info.get("status") in SEERR_MEDIA_AVAILABLE:
        return "available", seerr_id
    reqs = info.get("requests") or []
    mine = next((q for q in reqs if seerr_id and q.get("id") == seerr_id), None) \
        or next((q for q in reqs if plex_id and (q.get("requestedBy") or {}).get("plexId") == plex_id), None) \
        or (reqs[0] if reqs else None)
    if not mine:
        return None, None
    return SEERR_REQUEST_STATUS.get(mine.get("status"), "pending"), mine.get("id")


async def sync_requests(rows=None):
    """Uppdaterar önskningarnas status från Seerr."""
    if config.request_backend() != "seerr":
        return 0
    conn = db.connect()
    if rows is None:
        rows = conn.execute("""SELECT r.id, r.movie_id, r.status, r.seerr_id, r.media_type, u.plex_id
            FROM requests r JOIN users u ON u.id=r.user_id WHERE r.status NOT IN ('available')""").fetchall()
    changed = 0
    async with _lan_client() as c:
        for r in rows:
            is_tv = (r["media_type"] or "movie") == "tv" or r["movie_id"] > db.TV_OFFSET
            tmdb_id = r["movie_id"] - db.TV_OFFSET if r["movie_id"] > db.TV_OFFSET else r["movie_id"]
            try:
                status, sid = await seerr_status(c, "tv" if is_tv else "movie", tmdb_id, r["seerr_id"], r["plex_id"])
            except httpx.HTTPError:
                continue
            if status and (status != r["status"] or sid != r["seerr_id"]):
                conn.execute("UPDATE requests SET status=?, detail=?, seerr_id=?, updated_at=CURRENT_TIMESTAMP "
                             "WHERE id=?", (status, _seerr_detail(status), sid, r["id"]))
                changed += 1
    conn.commit()
    if changed:
        log.info("Seerr: %d önskningar fick ny status", changed)
    return changed


async def send_request(movie_row, user_row=None):
    """Skickar en önskan till Seerr (eller Radarr). Returnerar (status, detalj, seerr_id)."""
    backend = config.request_backend()
    is_tv = (movie_row["media_type"] or "movie") == "tv"
    tmdb_id = movie_row["id"] - db.TV_OFFSET if is_tv else movie_row["id"]
    async with _lan_client() as c:
        if backend == "seerr":
            plex_id = user_row["plex_id"] if user_row else None
            shared = config.shared_seerr_user()
            try:
                # Gemensam användare (admins val): alla önskningar går genom den, sidan minns vem som önskade.
                # Annars i den inloggades eget namn – aldrig i någon annan persons namn.
                su = await (shared_seerr_id(c) if shared else seerr_user_id(c, user_row))
            except httpx.HTTPError as ex:
                return "failed", f"Kunde inte läsa användarna i Seerr: {ex}", None
            if not su and shared:
                log.warning("Seerr-användaren %r (SEERR_REQUEST_USER) finns inte i Seerr", shared)
                return "failed", f"Seerr-användaren {shared} finns inte i Seerr. Be admin importera den i Seerr.", None
            if not su:
                return "failed", "Ditt Plex-konto finns inte i Seerr. Be admin importera Plex-användare i Seerr.", None
            if shared:
                plex_id = None
            body = {"mediaType": "tv", "mediaId": tmdb_id, "seasons": "all"} if is_tv \
                else {"mediaType": "movie", "mediaId": tmdb_id}
            r = await c.post(f"{config.SEERR_URL}/api/v1/request", json=body, headers=_seerr_headers(su))
            if r.status_code in (200, 201):
                d = r.json()
                st = SEERR_REQUEST_STATUS.get(d.get("status"), "pending")
                return st, _seerr_detail(st), d.get("id")
            if r.status_code == 409:
                st, sid = await seerr_status(c, "tv" if is_tv else "movie", tmdb_id, None, plex_id)
                st = st or "pending"
                d = _seerr_detail(st)
                return st, "Redan önskad i Seerr – " + (d[:1].lower() + d[1:]), sid
            if r.status_code == 403 and su:
                why = ""
                try:
                    why = str((r.json() or {}).get("message") or "")
                except ValueError:
                    why = r.text[:200]
                low = why.lower()
                who = f"Seerr-användaren {shared}" if shared else "ditt Seerr-konto"
                log.warning("Seerr nekade önskan (%s, tmdb %s): %s", "tv" if is_tv else "movie", tmdb_id, why or "403")
                if "quota" in low or "limit" in low:
                    return "failed", f"Seerr nekade: {who} har nått gränsen för antal önskningar (quota) – {why}", None
                if "blacklist" in low or "blocklist" in low:
                    return "failed", f"Seerr nekade: titeln är blockerad i Seerr – {why}", None
                return "failed", f"Seerr nekade: {who} saknar rätt att önska " + ("serier" if is_tv else "filmer") + (f" – {why}" if why else ""), None
            return "failed", f"Seerr svarade {r.status_code}: {r.text[:200]}", None
        if backend == "radarr" and is_tv:
            return "pending", "Radarr hanterar inte serier – sparad i önskelistan", None
        if backend == "radarr":
            h = {"X-Api-Key": config.RADARR_API_KEY}
            root = config.RADARR_ROOT_FOLDER
            if not root:
                rf = (await c.get(f"{config.RADARR_URL}/api/v3/rootfolder", headers=h)).json()
                root = rf[0]["path"] if rf else None
            qp = config.RADARR_QUALITY_PROFILE
            profiles = (await c.get(f"{config.RADARR_URL}/api/v3/qualityprofile", headers=h)).json()
            qid = next((p["id"] for p in profiles if str(p["id"]) == qp or p["name"] == qp), None) \
                or (profiles[0]["id"] if profiles else 1)
            body = {"tmdbId": movie_row["id"], "title": movie_row["title"], "year": movie_row["year"] or 0,
                    "qualityProfileId": qid, "rootFolderPath": root, "monitored": True,
                    "minimumAvailability": "released", "addOptions": {"searchForMovie": True}}
            r = await c.post(f"{config.RADARR_URL}/api/v3/movie", json=body, headers=h)
            if r.status_code in (200, 201):
                return "sent", "Tillagd i Radarr", None
            if r.status_code == 400 and "already" in r.text.lower():
                return "sent", "Finns redan i Radarr", None
            return "failed", f"Radarr svarade {r.status_code}: {r.text[:200]}", None
    return "pending", "Sparad i önskelistan", None
