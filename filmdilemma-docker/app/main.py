"""Fristående backend för Film Dilemma-kopian.

Serverar frontenden (web/) och ett eget API som ersätter api.filmdilemma.com.
Data kommer från TMDB (se tmdb_import.py) och Plex (se plex.py).
"""
import asyncio
import contextlib
import inspect
import json
import logging
import os
import random
import re
import shutil
import sys
import datetime
import time

import httpx

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import (FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response,
                                 StreamingResponse)
from starlette.middleware import Middleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.routing import Route

from . import bg
from .bg import body_sync
from . import webpush
from . import notices
from . import blocklist
from . import pfsense
from . import calendar_view
from . import swipe
from . import newsletter
from . import torrents
from . import mfa, selfupdate, quotes, fixer, extras, critics, awards, listsv, activity, lifecycle
from . import accounts, arr, auth, config, curated, invites, mailer, conncheck, db, imdb, tvdb, security, dilemma, player, plex, ratings, recs, requests_view, stats, wanted, subtitles, tmdb_import, userlists, rating_import, list_import, explore, plexcoll, riddle, prefs, taste
from .search import search
from .serializers import (UserState, list_summary, movie_card, movie_detail, person, poster_url)

log = logging.getLogger("app")
HERE = os.path.dirname(os.path.abspath(__file__))
WEB_SRC = os.environ.get("WEB_DIR", os.path.join(os.path.dirname(HERE), "web"))
WEB = os.environ.get("WEB_RUNTIME_DIR", "/tmp/fd-web")
LOCAL = os.path.join(HERE, "local")
CZ = WEB.rstrip("/") + "-cz"     # förkomprimerade kopior (.br/.gz) av sidans filer

ROUTES = []


def route(path, methods=("GET",)):
    """Registrerar en endpoint. Vanliga (synkrona) funktioner körs i en arbetstråd så att deras
    databasanrop inte stoppar event loopen (t.ex. medan Plex-synken eller en import håller skrivlåset)."""
    def deco(fn):
        handler = fn if inspect.iscoroutinefunction(fn) else bg.threaded(fn)
        ROUTES.append(Route(path, handler, methods=list(methods)))
        return fn
    return deco


def ok(data=None, status=200):
    return JSONResponse({"ok": True} if data is None else data, status_code=status)


def err(msg, status=400, code=None):
    return JSONResponse({"detail": msg, "code": code}, status_code=status)


def _page_ref(request):
    """Sidan anropet kommer från. Frontenden skickar den i X-FD-Page (Referer kan saknas eller
    vara avskalad i vissa mobila webbläsare); annars används Referer."""
    page = (request.headers.get("x-fd-page") or "")[:500]
    return page if page.startswith("/") else (request.headers.get("referer") or "")


def tv_mode(request):
    """True när anropet kommer från TV-shows- eller TV-förslag-sidan."""
    import urllib.parse
    ref = _page_ref(request)
    path = urllib.parse.urlparse(ref).path
    return path.startswith(("/tv-shows", "/tv-forslag", "/ka/tv-shows", "/ka/tv-forslag"))


def browse_media(request):
    """Movies-sidan visar filmer och serier tillsammans. Returnerar None (båda), "movie" eller "tv",
    eller False när anropet inte kommer från Movies-sidan."""
    import urllib.parse
    ref = urllib.parse.urlparse(_page_ref(request))
    if ref.path.rstrip("/") not in ("/movies", "/ka/movies"):
        return False
    m = (urllib.parse.parse_qs(ref.query).get("media") or [""])[0]
    return m if m in ("movie", "tv") else None


def _apply_media(request, p):
    if tv_mode(request):
        p["media"] = "tv"
        return
    if p.get("media") in ("movie", "tv"):
        return
    bm = browse_media(request)
    if bm == "tv":
        p["media"] = "tv"
    elif bm is None:
        p["include_tv"] = "1"


def current_user(request):
    return auth.user_from_request(request)


def uid(request):
    u = current_user(request)
    return u["id"] if u else None


def require_user(request):
    u = current_user(request)
    if not u:
        return None, err("Authentication required.", 401)
    return u, None


async def body_json(request):
    with contextlib.suppress(Exception):
        return await request.json()
    return {}


def merged_params(request, body=None):
    """Query-parametrar + JSON-kropp i ett objekt med getlist()."""
    class P(dict):
        def __init__(self, qp, extra):
            super().__init__()
            self._multi = {}
            for k in qp.keys():
                self._multi[k] = qp.getlist(k)
                self[k] = qp.get(k)
            for k, v in (extra or {}).items():
                self._multi[k] = v if isinstance(v, list) else [v]
                self[k] = v
        def getlist(self, k):
            return self._multi.get(k, [])
    return P(request.query_params, body if isinstance(body, dict) else {})


# ------------------------------------------------------------------ frontend

BRAND_REPLACEMENTS = [
    # Laddningsskärmen på film-/seriesidan: serier (id över TV_OFFSET) får "Loading tv-show details..."
    ('{message:(0,H.t)("Loading movie details...")}',
     '{message:(+((window.location.pathname.match(/\\/movies\\/(\\d+)/)||[])[1]||0)>1e9'
     '?"Loading tv-show details...":(0,H.t)("Loading movie details..."))}'),
    # Sökrutan i sidhuvudet (dator och mobil) söker både filmer och serier
    ('placeholder:(0,je.t)("Search movies..."),className:"w-full py-2.5', 'placeholder:"Search movie or tv-show...",className:"w-full py-2.5'),
    ('placeholder:(0,je.t)("Search movies..."),className:"w-full py-3', 'placeholder:"Search movie or tv-show...",className:"w-full py-3'),
    ('"aria-label":(0,je.t)("Search movies"),className:"inline-flex h-10', '"aria-label":"Search movie or tv-show",className:"inline-flex h-10'),
    # Namnet: Filmkväll, i Fraunces utan versaler (samma som inloggningssidan)
    ('{className:"fd-mq-word",children:[(0,o.jsxs)("span",{className:"fd-mq-w1",children:[(0,o.jsx)("span",'
     '{className:"fd-mq-initial",children:"F"}),"ilm"]})," ",(0,o.jsxs)("span",{className:"fd-mq-w2",children:['
     '(0,o.jsx)("span",{className:"fd-mq-initial",children:"D"}),"ilemma"]})]}',
     '{className:"fd-mq-word fd-wm-new",children:"Filmkv\u00e4ll"}'),
    ('children:[(0,o.jsx)("span",{className:"fd-wordmark-film",children:(0,i.t)("Film")}),(0,o.jsxs)("span",'
     '{className:"fd-wordmark-dilemma",children:[" ",(0,i.t)("Dilemma")]})]',
     'children:"Filmkv\u00e4ll"'),
    ('children:[(0,a.jsx)("span",{style:{color:"#F4EFE6"},children:"Film"})," ",(0,a.jsx)("span",'
     '{style:{color:s.JJ.plate},children:"Dilemma"})]',
     'children:"Filmkv\u00e4ll"'),
    ('"short_name": "Movies"', '"short_name": "Filmkväll"'),
    # Sökmotorer ska inte lista sidan (allt utom inloggningen är privat)
    ('<meta name="robots" content="index, follow"/>', '<meta name="robots" content="noindex, nofollow"/>'),
    # Get the app: bara iPhone (lägg till på hemskärmen); originalets Android-app på Google Play tas bort
    ('const r="ios"===n?[(0,g.jsx)(y,{},"ios"),(0,g.jsx)(f,{},"android")]:[(0,g.jsx)(f,{},"android"),(0,g.jsx)(y,{},"ios")];',
     'const r=[(0,g.jsx)(y,{},"ios")];'),
    ("Get the Filmkväll app on Google Play, or add the web app to your iPhone home screen. Free. No ads.",
     "Add Filmkväll to your iPhone home screen. Free. No ads."),
    ("Get the Film Dilemma app on Google Play, or add the web app to your iPhone home screen. Free. No ads.",
     "Add Filmkväll to your iPhone home screen. Free. No ads."),
    ("The full Film Dilemma experience as an app. Free. No ads. On Google Play now, App Store coming soon.",
     "Lägg Filmkväll på hemskärmen så öppnas den som en egen app."),
    ("iPhone apps can only be installed from the App Store. The App Store release is in progress. Until then, "
     "install the web app: it gets its own icon and runs full screen, just like a store app.",
     "Installera Filmkväll som webbapp: den får en egen ikon på hemskärmen och öppnas i helskärm, precis som en vanlig app."),
    # ... och bannern "Get the app for Android" som visas för Android-besökare
    ('function br(e){let t=e.pathname;return!e.minimalChrome&&', 'function br(e){return!1;let t=e.pathname;return!e.minimalChrome&&'),
    ("Dilemma Solver: one film for tonight", "Vad ska jag se? Ett förslag för ikväll"),
    ("Dilemma solver", "Vad ska jag se?"),
    ("What are you in the mood for?", "Vad är du sugen på?"),
    ("Dilemma Solver", "Vad ska jag se?"),
    ("Film Dilemma", "Filmkväll"),
    # Fliktiteln innan appen har startat (sidorna sätter sedan bara "Filmkväll", se views.js)
    ("<title>Movie Discovery, Ratings &amp; Lists | Filmkväll</title>", "<title>Filmkväll</title>"),
    ("<title>Movie Discovery, Ratings & Lists | Filmkväll</title>", "<title>Filmkväll</title>"),
    # Nya sidor: TV-shows (samma som Movies) och TV-förslag (samma som Vad ska jag se?)
    ('(0,S.jsx)(u.qh,{path:"/movies",element:(0,S.jsx)(T,{children:(0,S.jsx)(Ke,{})})}),',
     '(0,S.jsx)(u.qh,{path:"/movies",element:(0,S.jsx)(T,{children:(0,S.jsx)(Ke,{})})}),'
     '(0,S.jsx)(u.qh,{path:"/tv-shows",element:(0,S.jsx)(T,{children:(0,S.jsx)(Ke,{})})}),'),
    ('(0,S.jsx)(u.qh,{path:"/dilemma",element:(0,S.jsx)(T,{children:(0,S.jsx)(In,{})})}),',
     '(0,S.jsx)(u.qh,{path:"/dilemma",element:(0,S.jsx)(T,{children:(0,S.jsx)(In,{})})}),'
     '(0,S.jsx)(u.qh,{path:"/tv-forslag",element:(0,S.jsx)(T,{children:(0,S.jsx)(In,{})})}),'),
    # Egna vyer (Plex, Requests, Senaste): appen känner inte till adresserna och visar sin
    # "sidan finns inte"-sida (med sidhuvud och meny); views.js byter ut innehållet mot vyn.
    ("/favicon.svg?v=2", "/favicon.svg?v=4"),
    ("/favicon.ico?v=2", "/favicon.ico?v=4"),
]


LOGIN_GATE = (
    "<script>(function(){try{var p=location.pathname;"
    "if(!localStorage.getItem('access_token')&&!/^\\/(plex-login|embed\\/)/.test(p)){"
    "document.documentElement.style.visibility='hidden';"
    "location.replace('/plex-login?next='+encodeURIComponent(p+location.search+location.hash));}}catch(e){}})();</script>"
)


def prepare_web():
    """Kopierar frontenden och byter ut adresser så att inget går mot filmdilemma.com."""
    if os.path.isdir(WEB):
        shutil.rmtree(WEB)
    shutil.copytree(WEB_SRC, WEB)
    _drop_unused_fonts()
    _version_local()
    pub = config.PUBLIC_URL
    for root, _, files in os.walk(WEB):
        for f in files:
            if not f.endswith((".js", ".html", ".json", ".xml", ".txt")):
                continue
            p = os.path.join(root, f)
            with open(p, encoding="utf-8", errors="surrogateescape") as fh:
                s = fh.read()
            n = s.replace("https://api.filmdilemma.com", "").replace("https://filmdilemma.com", pub)
            # Ta bort originalets Amazon-affiliatetaggar
            n = n.replace('tag:"filmdilemma20-20"', 'tag:""').replace('"filmdilemma-22"', '""')
            if f.endswith(".html"):
                # iPhone zoomar in sidan när man trycker i ett textfält med text under 16 px och zoomar sedan inte
                # ut igen – sidan kunde då skrollas i sidled. maximum-scale=1 stoppar det; nypa-zoom fungerar ändå.
                n = re.sub(r'(<meta name="viewport" content="[^"]*initial-scale=1)(?![^"]*maximum-scale)',
                           r"\1,maximum-scale=1", n)
            # Nytt namn och ny logga: Filmkväll
            for old_s, new_s in BRAND_REPLACEMENTS:
                n = n.replace(old_s, new_s)
            if f == "index.html" and root == WEB:
                # Inte inloggad? Gå direkt till "Logga in via Plex" innan något annat visas
                n = n.replace("<head>", "<head>" + LOGIN_GATE, 1)
                n = _FONT_FACE_UNUSED.sub("", n)
                n = n.replace("</head>", local_url_html('<link rel="stylesheet" href="/local/fd-local.css">'
                                                        '<link rel="stylesheet" href="/local/views.css">'
                                                        '<link rel="stylesheet" href="/local/tour.css">'
                                                        '<script defer src="/local/views.js"></script>'
                                                        '<script defer src="/local/player.js"></script>'
                                                        '<script defer src="/local/fd-local.js"></script>'
                                                        '<script defer src="/local/tour.js"></script>') + '</head>')
            if n != s:
                with open(p, "w", encoding="utf-8", errors="surrogateescape") as fh:
                    fh.write(n)
    # Ny favicon och appikoner
    brand = os.path.join(LOCAL, "brand")
    for f in os.listdir(brand):
        shutil.copyfile(os.path.join(brand, f), os.path.join(WEB, f))
    _version_assets()
    _start_precompress()


# Typsnitt för georgisk och kyrillisk skrift: sidan är på svenska, så de behövs inte. Webbläsaren hämtar
# dem visserligen bara när sådana tecken visas, men reglerna gör index.html större och filerna tar plats.
_UNUSED_FONTS = ("fonts/ka", "fonts/literata-cyrillic-normal.woff2", "fonts/literata-cyrillic-italic.woff2",
                 "fonts/literata-cyrillic-ext-normal.woff2", "fonts/literata-cyrillic-ext-italic.woff2")
# Regler för typsnitten, och originalets lilla skript som förladdar de georgiska typsnitten på /ka-adresser
_FONT_FACE_UNUSED = re.compile(r"@font-face\s*\{[^}]*/fonts/(?:ka/|literata-cyrillic)[^}]*\}"
                               r"|<script>(?:(?!</script>).)*?/fonts/ka/(?:(?!</script>).)*</script>", re.S)


def _drop_unused_fonts():
    for rel in _UNUSED_FONTS:
        p = os.path.join(WEB, rel)
        if os.path.isdir(p):
            shutil.rmtree(p)
        elif os.path.isfile(p):
            os.remove(p)


# Version för filerna i app/local (innehållsbaserad, så att den bara byts när filerna faktiskt ändras).
# Adresser med ?v=<version> får cachas i ett år; en ny version ger en ny adress.
LOCAL_VERSION = None
_LOCAL_REF = re.compile(r'((?:href|src)=")(/local/[\w./-]+\.(?:js|css))(")')


def _version_local():
    import hashlib
    global LOCAL_VERSION
    h = hashlib.sha1((config.APP_BUILD or "").encode())
    for root, dirs, files in os.walk(LOCAL):
        dirs.sort()
        for f in sorted(files):
            with open(os.path.join(root, f), "rb") as fh:
                h.update(f.encode())
                h.update(fh.read())
    LOCAL_VERSION = h.hexdigest()[:10]


def local_url_html(html):
    """Lägger till ?v=<version> på /local/-filer i HTML, så att de kan cachas länge."""
    if not LOCAL_VERSION:
        _version_local()
    return _LOCAL_REF.sub(lambda m: f"{m.group(1)}{m.group(2)}?v={LOCAL_VERSION}{m.group(3)}", html)


# --- Komprimering -------------------------------------------------------------------------------------
# Sidans filer komprimeras en gång vid start (brotli och gzip, högsta nivå) och skickas sedan färdiga.
# Svar från API:t komprimeras i farten av GZipMiddleware längre ned.
_CZ_EXT = (".js", ".css", ".html", ".json", ".svg", ".xml", ".txt", ".map", ".ico")
try:
    import brotli
except ImportError:  # pragma: no cover - utan brotli används bara gzip
    brotli = None


def _cz_base(f):
    """Var de förkomprimerade kopiorna av filen f ligger (utan .br/.gz), eller None."""
    for base, tag in ((WEB, "web"), (LOCAL, "local")):
        if _inside(f, base):
            return os.path.join(CZ, tag, os.path.relpath(f, base))
    return None


def _precompress():
    import gzip
    t0 = time.time()
    done = 0
    for src in (WEB, LOCAL):
        for root, _, files in os.walk(src):
            for f in files:
                if not f.endswith(_CZ_EXT):
                    continue
                p = os.path.join(root, f)
                with open(p, "rb") as fh:
                    raw = fh.read()
                if len(raw) < 1024:
                    continue
                out = _cz_base(p)
                os.makedirs(os.path.dirname(out), exist_ok=True)
                variants = [(".gz", gzip.compress(raw, 9, mtime=0))]
                if brotli:
                    variants.append((".br", brotli.compress(raw, quality=11)))
                for ext, data in variants:
                    if len(data) < len(raw) * 0.9:
                        tmp = out + ext + ".tmp"
                        with open(tmp, "wb") as fh:
                            fh.write(data)
                        os.replace(tmp, out + ext)    # aldrig en halvskriven fil
                done += 1
    log.info("Förkomprimerade %d filer på %.1f s", done, time.time() - t0)


def _start_precompress():
    """Komprimerar i en egen tråd så att starten inte blir långsammare (GZip i farten används så länge)."""
    import threading
    if os.path.isdir(CZ):
        shutil.rmtree(CZ)

    def run():
        try:
            _precompress()
        except Exception as ex:  # noqa: BLE001
            log.warning("Förkomprimering misslyckades: %s", ex)
    threading.Thread(target=run, name="forkomprimering", daemon=True).start()


def _accepts(request):
    enc = set()
    for part in request.headers.get("accept-encoding", "").lower().split(","):
        name, _, q = part.strip().partition(";")
        if q.strip().replace(" ", "") in ("q=0", "q=0.0", "q=0.00", "q=0.000"):
            continue
        enc.add(name.strip())
    return enc


def send_file(request, f, headers=None, media_type=None):
    """FileResponse som skickar en förkomprimerad kopia (.br/.gz) när webbläsaren klarar det."""
    import mimetypes
    headers = dict(headers or {})
    if f.endswith(_CZ_EXT):
        headers["Vary"] = "Accept-Encoding"
        base = _cz_base(f)
        if base:
            accepted = _accepts(request)
            for enc, ext in (("br", ".br"), ("gzip", ".gz")):
                if enc in accepted and os.path.isfile(base + ext):
                    headers["Content-Encoding"] = enc
                    mt = media_type or mimetypes.guess_type(f)[0] or "text/plain"
                    return FileResponse(base + ext, headers=headers, media_type=mt)
    return FileResponse(f, headers=headers, media_type=media_type)


def _version_assets():
    """Lägger in en innehållsbaserad version i sökvägen till JS/CSS (/v/<hash>/static/...).

    Filnamnen från originalet ändras inte när vi byter text i dem, så utan detta skulle webbläsare
    fortsätta använda gamla cachade filer i ett år.
    """
    import hashlib
    global ASSET_VERSION
    h = hashlib.sha1()
    static = os.path.join(WEB, "static")
    for root, _, files in sorted(os.walk(static)):
        for f in sorted(files):
            with open(os.path.join(root, f), "rb") as fh:
                h.update(f.encode())
                h.update(fh.read())
    ASSET_VERSION = h.hexdigest()[:10]
    prefix = f"/v/{ASSET_VERSION}/static/"
    js_dir = os.path.join(static, "js")
    for f in os.listdir(js_dir):
        if f.startswith("main.") and f.endswith(".js"):
            p = os.path.join(js_dir, f)
            with open(p, encoding="utf-8", errors="surrogateescape") as fh:
                s = fh.read()
            s = s.replace('n.p="/"', f'n.p="/v/{ASSET_VERSION}/"', 1)
            with open(p, "w", encoding="utf-8", errors="surrogateescape") as fh:
                fh.write(s)
    idx = os.path.join(WEB, "index.html")
    with open(idx, encoding="utf-8") as fh:
        s = fh.read()
    s = s.replace('"/static/', '"' + prefix)
    with open(idx, "w", encoding="utf-8") as fh:
        fh.write(s)
    log.info("Frontend-version %s", ASSET_VERSION)


ASSET_VERSION = None
_VERSIONED = re.compile(r"^/v/[0-9a-f]{6,40}(/static/.*)$")


def _inside(path, folder):
    """Ligger sökvägen i mappen (inte bara en mapp som börjar med samma namn, som /tmp/fd-web2)?"""
    folder = os.path.normpath(folder)
    return path == folder or path.startswith(folder + os.sep)


async def spa(request: Request):
    path = request.url.path
    if path.startswith("/api/"):
        return await api_fallback(request)
    versioned = _VERSIONED.match(path)
    if versioned:
        path = versioned.group(1)
    f = os.path.normpath(os.path.join(WEB, path.lstrip("/")))
    if _inside(f, WEB) and os.path.isfile(f):
        # Versionerade filer (och typsnitt) får cachas länge; allt annat valideras om varje gång
        headers = {"Cache-Control": "public, max-age=31536000, immutable"} if versioned or "/fonts/" in path \
            else {"Cache-Control": "no-cache"}
        return send_file(request, f, headers)
    if re.search(r"\.(js|css|png|jpg|svg|ico|woff2?|map|json)$", path):
        return Response(status_code=404)
    return send_file(request, os.path.join(WEB, "index.html"), {"Cache-Control": "no-cache"})


@route("/local/{name:path}")
async def local_static(request):
    name = request.path_params["name"]
    f = os.path.normpath(os.path.join(LOCAL, name))
    if _inside(f, LOCAL) and os.path.isfile(f):
        # Med rätt ?v= får filen cachas länge; utan (eller med en gammal version) valideras den om varje gång
        cache_long = LOCAL_VERSION and request.query_params.get("v") == LOCAL_VERSION
        return send_file(request, f, {"Cache-Control": "public, max-age=31536000, immutable" if cache_long else "no-cache"})
    return Response(status_code=404)


@route("/api/local/version", methods=("GET",))
async def local_version(request):
    """Vilken version servern har nu – sidan jämför med sin egen och visar "Ny version" om de skiljer sig."""
    if not LOCAL_VERSION:
        _version_local()
    return JSONResponse({"local": LOCAL_VERSION, "assets": ASSET_VERSION, "build": (config.APP_BUILD or "dev")[:7]},
                        headers={"Cache-Control": "no-store"})


@route("/plex-login")
async def plex_login_page(request):
    return login_page()


@route("/onskningar")
async def requests_page_old(request):
    return RedirectResponse("/requests", status_code=301)


@route("/__fd/pass")
def fd_pass(request):
    return ok({"pass": "local", "ttl": 3600})


@route("/api/v1/pass-trade", methods=("POST",))
def pass_trade(request):
    return ok({"pass": "local", "ttl": 3600})


# ------------------------------------------------------------------ auth (bara Plex)

@route("/api/v1/auth/me", methods=("GET",))
def auth_me(request):
    u = current_user(request)
    if not u:
        return err("Not authenticated", 401)
    return ok(auth.user_json(u))


@route("/api/v1/auth/me", methods=("PUT", "PATCH"))
def auth_me_update(request):
    u, e = require_user(request)
    return e or ok(auth.user_json(u))


@route("/api/v1/auth/refresh", methods=("POST",))
async def auth_refresh(request):
    b = await body_json(request)
    conn = db.connect()
    row = conn.execute("SELECT u.* FROM refresh_tokens r JOIN users u ON u.id=r.user_id WHERE r.token=?",
                       (b.get("refresh_token", ""),)).fetchone()
    # Kontrollera med jämna mellanrum att Plex-kontot fortfarande har tillgång till servern
    if row and not await plex.reverify_user(row):
        resp = err("Kontot är avstängt." if accounts.is_local(row)
                   else "Ditt Plex-konto har inte längre tillgång till servern.", 401)
        auth.clear_session_cookie(resp)
        return resp
    t = auth.refresh(b.get("refresh_token", ""), request)
    if not t:
        resp = err("Invalid refresh token", 401)
        auth.clear_session_cookie(resp)
        return resp
    resp = ok(t)
    auth.set_session_cookie(resp, request, row["id"], t["session_id"])
    return resp


@route("/api/v1/auth/logout", methods=("POST",))
def auth_logout(request):
    b = body_sync(request)
    auth.revoke(b.get("refresh_token", ""))
    uid_c, sid_c = auth.verify_session(request.cookies.get(auth.SESSION_COOKIE))
    if uid_c and sid_c:
        auth.revoke_session(uid_c, sid_c)
    resp = ok()
    auth.clear_session_cookie(resp)
    return resp


@route("/api/local/login/email", methods=("POST",))
async def login_email(request):
    """Inloggning med e-post och lösenord för konton som administratören har skapat."""
    if rate_limited(request, "email-login", 10, 300):
        return err("För många inloggningsförsök. Vänta några minuter.", 429)
    b = await body_json(request)
    email, pw = str(b.get("email") or "").strip()[:200], str(b.get("password") or "")[:200]
    remember = b.get("remember", True) is not False
    if not email or not pw:
        return err("Fyll i e-post och lösenord.", 400)
    bid = blocklist.check_email(email)
    if bid:
        blocklist.hit(bid)
        security.log_event(request, "email", False, ident=email, reason="blockerad e-postadress")
        return err("Inloggningen är blockerad. Kontakta administratören.", 403)
    ip = _client_ip(request)
    known = db.connect().execute("SELECT id FROM users WHERE auth='local' AND lower(email)=lower(?)", (email,)).fetchone()
    left = security.lock_status(email, ip, trusted=bool(known and mfa.trusted(request, known["id"])))
    if left:
        security.log_event(request, "email", False, ident=email, reason="spärrad")
        return err(f"För många felaktiga försök. Försök igen om {security.fmt_wait(left)}.", 429)
    row = await asyncio.to_thread(accounts.authenticate, email, pw)
    if not row:
        return _email_failure(request, email, "fel lösenord")
    if row["disabled"] or row["blocked"]:
        # Samma svar som vid fel lösenord: svaret får inte avslöja att lösenordet var rätt
        security.log_event(request, "email", False, user_id=row["id"], ident=email, reason="blockerat")
        security.add_alert("blocked_attempt", user_id=row["id"], ident=email, request=request, dedupe=3600,
                           detail="med e-post och lösenord")
        return err(_BAD_LOGIN, 401)
    # Tvåstegsverifiering: en kod till kontots e-post (om inte enheten är betrodd). Spärren nollställs först
    # när hela inloggningen har lyckats.
    if mfa.needed(row) and not mfa.trusted(request, row["id"]):
        if not mailer.configured():
            security.log_event(request, "email", False, user_id=row["id"], ident=email,
                               reason="inloggningskod krävs men e-post är inte inställd")
            security.add_alert("mfa_mail", user_id=row["id"], ident=email, request=request, dedupe=3600,
                               detail="kunde inte logga in: inloggningskod krävs men e-post (SMTP) är inte inställd")
            return err("Inloggningskoden kan inte skickas eftersom e-post inte är inställd på servern. "
                       "Kontakta administratören.", 503)
        try:
            cid = await mfa.start(row, remember)
        except Exception as ex:  # noqa: BLE001
            log.warning("Inloggningskod kunde inte skickas till användare %s: %s", row["id"], ex)
            security.log_event(request, "email", False, user_id=row["id"], ident=email, reason="koden kunde inte skickas")
            return err("Inloggningskoden kunde inte skickas just nu. Försök igen om en stund eller kontakta administratören.", 503)
        security.log_event(request, "email", True, user_id=row["id"], ident=email, reason="lösenord ok – kod skickad")
        return ok({"status": "mfa", "challenge": cid, "sent_to": mfa.mask(row["email"]), "code_ttl": mfa.CODE_TTL // 60,
                   "trust_days": mfa.TRUST_DAYS})
    return _finish_email_login(request, row, email, remember=remember)


_BAD_LOGIN = "Fel e-post eller lösenord."


def _email_failure(request, email, reason):
    """Felaktigt lösenord eller felaktig kod: räkna mot spärren, logga och varna adminen vid spärr."""
    lock = security.register_failure(email, _client_ip(request))
    security.log_event(request, "email", False, ident=email, reason=reason)
    if lock:
        log.warning("E-postkonto %s spärrat i %s s efter för många fel", email, lock)
        urow = db.connect().execute("SELECT id FROM users WHERE lower(email)=lower(?)", (email,)).fetchone()
        security.add_alert("locked", user_id=urow["id"] if urow else None, ident=email, request=request,
                           detail=f"spärrat i {security.fmt_wait(lock)} efter för många felaktiga försök")
        return err(f"För många felaktiga försök. Försök igen om {security.fmt_wait(lock)}.", 429)
    return err(_BAD_LOGIN if reason == "fel lösenord" else "Fel kod.", 401)


def _finish_email_login(request, row, email, trust_token=None, remember=True):
    security.clear_after_login(email, _client_ip(request))
    security.log_event(request, "email", True, user_id=row["id"], ident=email)
    conn = db.connect()
    conn.execute("UPDATE users SET last_login=CURRENT_TIMESTAMP WHERE id=?", (row["id"],))
    conn.commit()
    tokens = auth.issue_tokens(row["id"], request, remember=remember)
    resp = ok({"status": "ok", **tokens, "user": auth.user_json(row),
               "must_change_password": bool(row["must_change_password"])})
    auth.set_session_cookie(resp, request, row["id"], tokens["session_id"])
    if trust_token:
        resp.set_cookie(mfa.TRUST_COOKIE, trust_token, max_age=mfa.TRUST_DAYS * 86400, httponly=True, samesite="lax",
                        secure=auth.cookie_secure(request), path="/api/local/login/")
    return resp


@route("/api/local/login/email/code", methods=("POST",))
async def login_email_code(request):
    """Steg två: {challenge, code, remember} – rätt kod ger inloggningen. {challenge, resend: true} skickar en ny kod."""
    if rate_limited(request, "email-code", 20, 300):
        return err("För många försök. Vänta några minuter.", 429)
    b = await body_json(request)
    cid = str(b.get("challenge") or "")[:100]
    if b.get("resend"):
        try:
            good, why = await mfa.resend(cid)
        except Exception as ex:  # noqa: BLE001
            log.warning("Ny inloggningskod kunde inte skickas: %s", ex)
            return err("Koden kunde inte skickas just nu. Försök igen om en stund.", 503)
        return ok({"sent": True}) if good else err(why, 400)
    owner = mfa.challenge_user(cid)
    orow = db.connect().execute("SELECT id, email FROM users WHERE id=?", (owner,)).fetchone() if owner else None
    if orow and orow["email"]:
        left = security.lock_status(orow["email"], _client_ip(request), trusted=mfa.trusted(request, orow["id"]))
        if left:
            return err(f"För många felaktiga försök. Försök igen om {security.fmt_wait(left)}.", 429)
    uid_, why, remember = mfa.verify(cid, b.get("code"))
    if not uid_:
        if orow and orow["email"] and why.startswith("Fel kod"):
            # Felaktiga koder räknas mot kontots spärr precis som felaktiga lösenord
            resp = _email_failure(request, orow["email"], "fel inloggningskod")
            if resp.status_code == 429:
                return resp
        return err(why, 401)
    row = db.connect().execute("SELECT * FROM users WHERE id=?", (uid_,)).fetchone()
    if not row or row["disabled"] or row["blocked"]:
        return err("Kontot är blockerat. Kontakta administratören.", 403)
    return _finish_email_login(request, row, row["email"], mfa.trust(row["id"]) if remember else None,
                               remember=remember)


def _admin_nets():
    import ipaddress
    raw = config.ADMIN_NETWORKS.strip().lower()
    if raw in ("any", "*", "all"):
        return None
    nets = []
    for part in raw.split(","):
        try:
            nets.append(ipaddress.ip_network(part.strip(), strict=False))
        except ValueError:
            if part.strip():
                log.warning("ADMIN_NETWORKS: ogiltigt nät %r", part)
    return nets


_ADMIN_NETS = None


def admin_here(request):
    """Får administratörsfunktionerna användas härifrån (besökarens IP i ADMIN_NETWORKS)?"""
    import ipaddress
    global _ADMIN_NETS
    if _ADMIN_NETS is None:
        _ADMIN_NETS = _admin_nets() or []
        if config.ADMIN_NETWORKS.strip().lower() in ("any", "*", "all"):
            log.warning("ADMIN_NETWORKS=%s: administratörsfunktionerna kan användas från hela internet",
                        config.ADMIN_NETWORKS.strip())
            _ADMIN_NETS = ["any"]
    if _ADMIN_NETS == ["any"]:
        return True
    try:
        ip = ipaddress.ip_address(_client_ip(request))
    except ValueError:
        return False
    return any(ip in n for n in _ADMIN_NETS)


def _admin_access(request):
    """För adminen: vilken adress servern ser och om adminsidorna får användas därifrån."""
    raw = config.ADMIN_NETWORKS.strip()
    return {"ip": _client_ip(request), "allowed": admin_here(request),
            "networks": ["any"] if raw.lower() in ("any", "*", "all") else [str(n) for n in (_admin_nets() or [])],
            "behind_proxy": bool(config.TRUSTED_PROXIES)}


def _require_admin(request):
    u, e = require_user(request)
    if e:
        return None, e
    if not u["is_admin"]:
        return None, err("Bara administratören kan göra det här.", 403)
    if not admin_here(request):
        return None, err("Användare och Anslutningar kan bara användas hemifrån (ADMIN_NETWORKS). "
                         "Servern ser din adress som %s." % _client_ip(request), 403)
    return u, None


@route("/api/local/streamforge", methods=("GET",))
async def local_streamforge(request):
    """Admin: adress till StreamForge och om den svarar / får visas inbäddad på Filmkväll."""
    u, e = _require_admin(request)
    if e:
        return e
    return await _embed_status(request, config.STREAMFORGE_URL)


async def _embed_status(request, url):
    """Svarar tjänsten på url, och får den visas i en ram på Filmkväll?"""
    if not url:
        return ok({"configured": False})
    up, embeddable, why = None, None, None
    # Sidan Filmkväll visas på: adressen besökaren använder (Host), plus PUBLIC_URL
    sites = {h for h in (str(request.headers.get("host") or "").split(":")[0].lower(),
                         re.sub(r"^https?://", "", config.PUBLIC_URL.lower()).split("/")[0].split(":")[0]) if h}
    try:
        async with httpx.AsyncClient(timeout=6, follow_redirects=True) as c:
            r = await c.get(url + "/")
        up = r.status_code < 500
        xfo = (r.headers.get("x-frame-options") or "").strip()
        csp = " ".join(r.headers.get_list("content-security-policy")).lower()
        fa = re.search(r"frame-ancestors([^;]*)", csp)

        def allowed(src):
            src = src.strip("'\"").lower()
            if src == "*":
                return True
            host = re.sub(r"^https?://", "", src).split("/")[0].split(":")[0]
            if host.startswith("*."):
                return any(h.endswith(host[1:]) for h in sites)
            return host in sites
        if fa:
            embeddable = any(allowed(x) for x in fa.group(1).split())
            if not embeddable:
                why = "frame-ancestors" + fa.group(1)
        elif xfo.lower() in ("deny", "sameorigin"):
            embeddable, why = False, "X-Frame-Options: " + xfo
        else:
            embeddable = True
    except (httpx.HTTPError, ValueError):
        up = None        # servern når den kanske inte inifrån – webbläsaren får försöka ändå
    return ok({"configured": True, "url": url, "up": up, "embeddable": embeddable, "why": why})


def _require_updater(request):
    """Uppdatera Filmkväll får användas även utanför hemnätet (ADMIN_NETWORKS): bara Plex-ägaren,
    och själva uppdateringen kräver dessutom en kod som mejlas till ägaren."""
    u, e = require_user(request)
    if e:
        return None, e
    if not u["is_admin"]:
        return None, err("Bara administratören kan göra det här.", 403)
    return u, None


@route("/api/local/admin/update", methods=("GET",))
def admin_update_status(request):
    """Uppdatera Filmkväll: status (bara Plex-ägaren ser knappen)."""
    u, e = _require_updater(request)
    if e:
        return e
    return ok(selfupdate.status(u))


@route("/api/local/admin/update/start", methods=("POST",))
async def admin_update_start(request):
    """Steg 1: mejla en kod till ägarens e-post."""
    u, e = _require_updater(request)
    if e:
        return e
    if not selfupdate.allowed(u):
        return err("Bara Plex-serverns ägare kan uppdatera Filmkväll.", 403)
    if not selfupdate.configured():
        return err("Uppdatering från sidan är inte inställd (UPDATE_URL saknas).", 400)
    if not mailer.configured() or not u["email"]:
        return err("E-post är inte inställd, så koden kan inte skickas.", 400)
    if rate_limited(request, "selfupdate-start", 5, 900):
        return err("För många försök. Vänta en stund.", 429)
    try:
        cid = await selfupdate.start(u)
    except Exception as ex:  # noqa: BLE001
        log.warning("Uppdateringskod kunde inte skickas: %s", ex)
        return err("Koden kunde inte skickas. Kontrollera e-postinställningarna.", 502)
    return ok({"challenge": cid, "sent_to": mfa.mask(u["email"]), "code_ttl": selfupdate.CODE_TTL // 60})


@route("/api/local/admin/update/confirm", methods=("POST",))
def admin_update_confirm(request):
    """Steg 2: rätt kod startar uppdateringen."""
    u, e = _require_updater(request)
    if e:
        return e
    if not selfupdate.allowed(u) or not selfupdate.configured():
        return err("Bara Plex-serverns ägare kan uppdatera Filmkväll.", 403)
    if rate_limited(request, "selfupdate-confirm", 15, 900):
        return err("För många försök. Vänta en stund.", 429)
    b = body_sync(request)
    b = b if isinstance(b, dict) else {}
    why = selfupdate.verify(u, b.get("challenge"), b.get("code"))
    if why:
        return err(why, 400)
    if not selfupdate.launch(u):
        return err("En uppdatering pågår redan.", 409)
    return ok({"status": "started", "started": selfupdate.STARTED_AT})


@route("/api/local/admin/users", methods=("GET", "POST"))
async def admin_users(request):
    u, e = _require_admin(request)
    if e:
        return e
    if request.method == "GET":
        await plex.import_users_if_stale(600, timeout=8)   # nya Plex-konton syns utan att trycka Importera
        secs = [{"key": r["key"], "title": r["title"], "type": r["type"]}
                for r in db.connect().execute("SELECT * FROM plex_sections ORDER BY rowid")]
        return ok({"users": accounts.list_users(), "sections": secs, "min_password": accounts.MIN_PASSWORD,
                   "plex_import_at": int(db.get_meta("plex_users_import_at") or 0) or None,
                   "plex_nightly_at": int(db.get_meta("plex_nightly_at") or 0) or None, "nightly_hour": config.NIGHTLY_HOUR,
                   "me": u["id"], "radarr": arr.configured("radarr"), "sonarr": arr.configured("sonarr"),
                   "req_default_limit": accounts.default_limit()})
    b = await body_json(request)
    if blocklist.check_email(b.get("email")):
        return err("E-postadressen är blockerad. Ta bort blockeringen under Blockerat först.", 400)
    try:
        rq = b.get("requests") or {}
        uid = await asyncio.to_thread(accounts.create, u["id"], b.get("name"), b.get("email"), b.get("password"),
                                      b.get("sections"), bool(b.get("is_admin")), bool(rq.get("movies")),
                                      bool(rq.get("tv")), b.get("req_limit", rq.get("per_week")))
    except accounts.AccountError as ex:
        return err(str(ex), 400)
    log.info("E-postkonto %s skapat av %s", uid, u["username"])
    return ok({"id": uid, "users": accounts.list_users()})


# ------------------------------------------------------------------ gemensamt filmval (swipe)

def _swipe_cards(deck):
    if not deck:
        return []
    conn = db.connect()
    rows = {r["id"]: r for r in conn.execute("SELECT * FROM movies WHERE id IN (%s)" % ",".join(str(int(i)) for i in deck))}
    plex_ids = {r[0] for r in conn.execute("SELECT tmdb_id FROM plex_library WHERE tmdb_id IN (%s)"
                                           % ",".join(str(int(i)) for i in deck))}
    out = []
    for mid in deck:
        r = rows.get(mid)
        if not r:
            continue
        out.append({"id": mid, "title": r["title"], "year": r["year"], "poster": r["poster_path"],
                    "backdrop": r["backdrop_path"], "overview": (r["overview"] or "")[:420],
                    "rating": round(r["vote_average"] or 0, 1) or None, "runtime": r["runtime"],
                    "genres": db.jl(r["genres"])[:3], "tv": (r["media_type"] or "movie") == "tv",
                    "in_plex": mid in plex_ids})
    return out


@route("/api/local/swipe", methods=("GET", "POST"))
def swipe_root(request):
    u, e = require_user(request)
    if e:
        return e
    if request.method == "GET":
        return ok({"sessions": swipe.my_sessions(u["id"]), "has_plex": bool(_plex_lids(u)),
                   "people": swipe.people(u["id"])})
    if rate_limited(request, "swipe-new", 20, 3600):
        return err("Du har skapat många sessioner. Vänta en stund.", 429)
    b = body_sync(request)
    conn = db.connect()
    exclude = [r[0] for r in conn.execute("SELECT movie_id FROM watched WHERE user_id=?", (u["id"],))] \
        if b.get("skip_seen") else []
    try:
        code = swipe.create(u["id"], _plex_lids(u) if b.get("source") == "plex" else set(), b.get("source"),
                            b.get("media"), b.get("genres"), exclude,
                            night=b.get("night") if isinstance(b.get("night"), dict) else None)
    except ValueError as ex:
        return err(str(ex), 400)
    if b.get("night"):
        bg.spawn(_safe(swipe.push_invite(code, u["username"])))
    return ok({"code": code})


@route("/api/local/swipe/{code}", methods=("GET",))
def swipe_get(request):
    u, e = require_user(request)
    if e:
        return e
    st = swipe.state(request.path_params["code"], u["id"], _swipe_cards)
    if not st:
        return err("Sessionen finns inte eller har gått ut (de gäller ett dygn).", 404)
    return ok(st)


@route("/api/local/swipe/{code}/join", methods=("POST",))
def swipe_join(request):
    u, e = require_user(request)
    if e:
        return e
    try:
        if not swipe.join(request.path_params["code"], u["id"]):
            return err("Sessionen finns inte eller har gått ut.", 404)
    except ValueError as ex:
        return err(str(ex), 400)
    return ok(swipe.state(request.path_params["code"], u["id"], _swipe_cards))


@route("/api/local/swipe/{code}/vote", methods=("POST",))
def swipe_vote(request):
    u, e = require_user(request)
    if e:
        return e
    b = body_sync(request)
    if not swipe.vote(request.path_params["code"], u["id"], int(b.get("movie_id") or 0), bool(b.get("yes"))):
        return err("Kunde inte spara.", 400)
    st = swipe.state(request.path_params["code"], u["id"], lambda deck: [])
    return ok({k: st[k] for k in ("matches", "almost", "members", "yes_count")})


@route("/api/local/swipe/{code}/rsvp", methods=("POST",))
def swipe_rsvp(request):
    """Svar på en inbjudan till en inbokad kväll: yes / maybe / no."""
    u, e = require_user(request)
    if e:
        return e
    b = body_sync(request)
    if not swipe.set_rsvp(request.path_params["code"], u["id"], str(b.get("rsvp") or "")):
        return err("Kunde inte spara svaret.", 400)
    return ok(swipe.state(request.path_params["code"], u["id"], lambda deck: []))


@route("/api/local/swipe/{code}/decide", methods=("POST",))
def swipe_decide(request):
    """Den som bokat stänger röstningen i förtid – vinnaren utses direkt."""
    u, e = require_user(request)
    if e:
        return e
    try:
        s = swipe.decide(request.path_params["code"], u["id"])
    except PermissionError as ex:
        return err(str(ex), 403)
    if not s:
        return err("Röstningen är redan stängd.", 400)
    bg.spawn(_safe(swipe.push_decided(s)))
    return ok(swipe.state(s["code"], u["id"], _swipe_cards))


@route("/api/local/swipe/{code}/cancel", methods=("POST",))
def swipe_cancel(request):
    u, e = require_user(request)
    if e:
        return e
    try:
        s = swipe.cancel(request.path_params["code"], u["id"])
    except PermissionError as ex:
        return err(str(ex), 403)
    if not s:
        return err("Kvällen finns inte.", 404)
    webpush.notify_users_bg(swipe.audience(s["code"], exclude=[u["id"]]), f"❌ {s['title']} är inställd",
                            f"{u['username']} har ställt in kvällen {swipe.when_text(s['starts_at'])}.", "/swipe",
                            f"night-{s['code']}")
    return ok({"cancelled": True})


# ------------------------------------------------------------------ kalender

@route("/api/local/nytt", methods=("GET",))
async def local_news(request):
    """Nytt i Plex senaste veckan (för personen) och personens veckobrevsinställningar."""
    u, e = require_user(request)
    if e:
        return e
    newsletter.KEYS_FN = newsletter.KEYS_FN or _visible_section_keys
    days = max(1, min(30, int(request.query_params.get("days") or 7)))
    d = await newsletter.digest(u, days)
    return ok({**d, "settings": newsletter.settings(u), "summary": newsletter._count_text(d)})


@route("/api/local/nytt/settings", methods=("PUT",))
def local_news_settings(request):
    """{email, push, prompted} – prompted sätts när bannern klickats bort (visas aldrig igen)."""
    u, e = require_user(request)
    if e:
        return e
    b = body_sync(request)
    email = b.get("email")
    if email and not u["email"]:
        return err("Ditt konto har ingen e-postadress.", 400)
    newsletter.save(u["id"], email=email, push=b.get("push"), prompted=True if b.get("prompted") or
                    "email" in b or "push" in b else None)
    return ok({"settings": newsletter.settings(db.connect().execute("SELECT * FROM users WHERE id=?",
                                                                    (u["id"],)).fetchone())})


@route("/api/local/nytt/send", methods=("POST",))
async def local_news_send(request):
    """Skicka veckobrevet till mig nu (för att se hur det ser ut)."""
    u, e = require_user(request)
    if e:
        return e
    if rate_limited(request, "news-send-%s" % u["id"], 3, 3600):
        return err("Du har redan skickat några – vänta en stund.", 429)
    newsletter.KEYS_FN = newsletter.KEYS_FN or _visible_section_keys
    b = await body_json(request)
    r = await newsletter.send_to(u, email=b.get("email", True), push=b.get("push", True))
    if r["empty"]:
        return err("Inget nytt i Plex den senaste veckan – inget att skicka.", 400)
    if isinstance(r["email"], str):
        return err("E-posten kunde inte skickas: " + r["email"], 502)
    return ok(r)


@route("/api/local/admin/nytt/template", methods=("GET", "PUT", "DELETE"))
def admin_news_template(request):
    """Mallen för veckobrevet: GET (mall, standard, variabler), PUT {mall} sparar, DELETE återställer."""
    u, e = _alerts_admin(request)
    if e:
        return e
    if request.method == "PUT":
        newsletter.save_template(body_sync(request))
    elif request.method == "DELETE":
        db.set_meta("news_template", "")
    return ok({"template": newsletter.template(), "default": newsletter.DEFAULT_TEMPLATE,
               "limits": newsletter.TEMPLATE_LIMITS, "variables": newsletter.VARIABLES,
               "subscribers": db.connect().execute(
                   "SELECT COUNT(*) FROM users WHERE COALESCE(news_email,0)=1 OR COALESCE(news_push,0)=1").fetchone()[0]})


async def _news_sample(u):
    """Förhandsvisningen använder adminens egen vecka; är den tom visas några exempeltitlar ur Plex."""
    newsletter.KEYS_FN = newsletter.KEYS_FN or _visible_section_keys
    d = await newsletter.digest(u)
    if d["movies"] or d["shows"] or d["episodes"]:
        return d, False
    d = await newsletter.digest(u, 60)
    if not (d["movies"] or d["shows"] or d["episodes"]):
        rows = db.connect().execute("""SELECT m.id, m.title, m.year, m.poster_path, m.vote_average FROM plex_library p
                                       JOIN movies m ON m.id=p.tmdb_id WHERE m.poster_path IS NOT NULL
                                       ORDER BY m.popularity DESC LIMIT 4""").fetchall()
        d["movies"] = [{"id": r["id"], "title": r["title"], "year": r["year"], "added_at": int(time.time()),
                        "poster": poster_url(r["poster_path"], "w342"),
                        "rating": round(r["vote_average"], 1) if r["vote_average"] else None} for r in rows]
    return d, True


@route("/api/local/admin/nytt/preview", methods=("POST",))
async def admin_news_preview(request):
    """Förhandsvisa veckobrevet med en (osparad) mall. {mall, send: true} skickar det dessutom till mig."""
    u, e = _alerts_admin(request)
    if e:
        return e
    b = await body_json(request)
    tpl = newsletter.clean_template(b.get("template") or {})
    d, sample = await _news_sample(u)
    subject, text, html_body = newsletter.email_body(u["username"] or "", d, tpl)
    sent = None
    if b.get("send"):
        if not u["email"]:
            return err("Ditt konto har ingen e-postadress.", 400)
        if not mailer.configured():
            return err("E-post är inte inställt (SMTP).", 400)
        if rate_limited(request, "news-test-%s" % u["id"], 5, 3600):
            return err("Du har skickat flera test – vänta en stund.", 429)
        try:
            await mailer.send(u["email"], subject, text, html_body)
        except Exception as ex:  # noqa: BLE001
            return err("Kunde inte skicka: %s" % ex, 502)
        sent = u["email"]
    return ok({"subject": subject, "html": html_body, "text": text, "sample": sample, "sent": sent})


@route("/api/local/kalender", methods=("GET",))
async def calendar_get(request):
    u, e = require_user(request)
    if e:
        return e
    mine = await calendar_view.for_user(u["id"])
    try:
        up = await asyncio.wait_for(calendar_view.upcoming(), 15)
    except Exception as ex:  # noqa: BLE001
        log.info("Kommande titlar kunde inte hämtas: %s", ex)
        up = {"movies": [], "tv": []}
    conn = db.connect()
    ids = [m["id"] for m in up.get("movies", [])] + [s["id"] for s in up.get("tv", [])]
    plex_ids = calendar_view._in_plex(conn, ids)
    have = set(calendar_view._titles(conn, ids))
    st = UserState(u["id"])
    for it in up.get("movies", []) + up.get("tv", []):
        it["in_plex"] = it["id"] in plex_ids
        it["linkable"] = it["id"] in have
        it["watchlist"] = it["id"] in st.watchlist
    can_auto = accounts.can_request(u, "movie") and (not accounts.is_local(u) or arr.configured("radarr"))
    nights = await bg.run_db(swipe.nights_for_user, u["id"], int(time.time()) - 7 * 86400)
    return ok({**mine, "nights": nights, "upcoming": {"movies": up.get("movies", []), "tv": up.get("tv", [])},
               "can_auto": bool(can_auto)})


@route("/api/local/kalender/auto", methods=("PUT",))
def calendar_auto(request):
    u, e = require_user(request)
    if e:
        return e
    b = body_sync(request)
    mid = int(b.get("movie_id") or 0)
    if not mid or mid > db.TV_OFFSET or not _movie_row(mid):
        return err("Bara filmer kan önskas automatiskt.", 400)
    if b.get("on") and not accounts.can_request(u, "movie"):
        return err("Ditt konto får inte önska filmer. Be administratören.", 403)
    calendar_view.set_auto(u["id"], mid, bool(b.get("on")))
    return ok({"movie_id": mid, "auto": bool(b.get("on"))})


@route("/api/local/kalender/watchlist", methods=("PUT",))
def calendar_watch(request):
    """Bevaka en kommande titel direkt från kalendern."""
    u, e = require_user(request)
    if e:
        return e
    b = body_sync(request)
    mid = int(b.get("movie_id") or 0)
    if not _movie_row(mid):
        return err("Titeln finns inte (än) – försök igen om en stund.", 404)
    conn = db.connect()
    if b.get("on"):
        conn.execute("INSERT OR IGNORE INTO watchlist(user_id, movie_id) VALUES(?,?)", (u["id"], mid))
    else:
        conn.execute("DELETE FROM watchlist WHERE user_id=? AND movie_id=?", (u["id"], mid))
    conn.commit()
    return ok({"movie_id": mid, "watchlist": bool(b.get("on"))})


# ------------------------------------------------------------------ inbjudningslänkar

@route("/api/local/admin/invites", methods=("GET", "POST"))
async def admin_invites(request):
    u, e = _require_admin(request)
    if e:
        return e
    if request.method == "GET":
        return ok({"invites": invites.list_all(), "mail": mailer.configured()})
    b = await body_json(request)
    send_to = str(b.get("email") or "").strip()
    if send_to and blocklist.check_email(send_to):
        return err("E-postadressen är blockerad.", 400)
    if b.get("send") and not send_to:
        return err("Ange e-postadressen som inbjudan ska skickas till.", 400)
    if b.get("send") and not mailer.configured():
        return err("E-post är inte inställt (SMTP) – kopiera länken i stället.", 400)
    rq = b.get("requests") if isinstance(b.get("requests"), dict) else {}
    try:
        iid, token = invites.create(u["id"], b.get("name"), send_to, b.get("days") or 7, b.get("sections"),
                                    bool(rq.get("movies")), bool(rq.get("tv")), rq.get("per_week"))
    except invites.InviteError as ex:
        return err(str(ex), 400)
    sent, mail_err = False, None
    if b.get("send"):
        try:
            await invites.send(iid, token, send_to, u["username"])
            sent = True
        except Exception as ex:  # noqa: BLE001
            log.warning("Inbjudan kunde inte skickas: %s", ex)
            mail_err = "E-posten kunde inte skickas – kopiera länken och skicka den själv."
    log.info("Inbjudan %s skapad av %s (skickad: %s)", iid, u["username"], sent)
    return ok({"id": iid, "link": invites.link(token), "sent": sent, "mail_error": mail_err,
               "invites": invites.list_all()})


@route("/api/local/admin/invites/{iid:int}", methods=("DELETE",))
def admin_invite_revoke(request):
    u, e = _require_admin(request)
    if e:
        return e
    if not invites.revoke(request.path_params["iid"]):
        return err("Inbjudan finns inte eller är redan använd.", 404)
    return ok({"invites": invites.list_all()})


@route("/inbjudan/{token}")
def invite_page(request):
    with open(os.path.join(LOCAL, "invite.html"), encoding="utf-8") as fh:
        return HTMLResponse(local_url_html(fh.read()), headers={"Cache-Control": "no-store", "Referrer-Policy": "strict-origin-when-cross-origin"})


@route("/api/local/invite/{token}", methods=("GET", "POST"))
async def invite_api(request):
    if rate_limited(request, "invite", 20, 600):
        return err("För många försök. Vänta några minuter.", 429)
    token = request.path_params["token"][:100]
    if request.method == "GET":
        r = invites.lookup(token)
        if not r:
            return err("Inbjudan är inte giltig längre – den kan ha använts, gått ut eller tagits bort. Be om en ny länk.", 404)
        return ok({"name": r["name"] or "", "email": r["email"] or "", "email_locked": bool(r["email"]),
                   "expires_at": r["expires_at"], "min_password": accounts.MIN_PASSWORD})
    b = await body_json(request)
    email = str(b.get("email") or "").strip()[:200]
    bid = blocklist.check_email(email)
    if bid:
        blocklist.hit(bid)
        return err("E-postadressen är blockerad.", 403)
    try:
        new_id = await asyncio.to_thread(invites.accept, token, b.get("name"), email, str(b.get("password") or "")[:200])
    except invites.InviteError as ex:
        return err(str(ex), 400)
    row = db.connect().execute("SELECT * FROM users WHERE id=?", (new_id,)).fetchone()
    security.log_event(request, "email", True, user_id=new_id, ident=row["email"], reason="inbjudan")
    tokens = auth.issue_tokens(new_id, request)
    resp = ok({"status": "ok", **tokens, "user": auth.user_json(row)})
    auth.set_session_cookie(resp, request, new_id, tokens["session_id"])
    log.info("Inbjudan använd: nytt konto %s", new_id)
    return resp


@route("/api/local/admin/users/plex-check", methods=("POST",))
async def admin_users_plex_check(request):
    """Kör den nattliga kontrollen mot Plex nu och visar resultatet."""
    u, e = _require_admin(request)
    if e:
        return e
    if not plex.configured():
        return err("Plex-servern är inte konfigurerad.", 400)
    if rate_limited(request, "plexcheck", 6, 300):
        return err("Vänta några minuter innan du kör kontrollen igen.", 429)
    res = await plex.nightly_check(force=True)
    return ok({"result": res, "users": accounts.list_users(),
               "plex_nightly_at": int(db.get_meta("plex_nightly_at") or 0) or None})


@route("/api/local/admin/users/import-plex", methods=("POST",))
async def admin_users_import_plex(request):
    """Hämtar alla Plex-konton med tillgång till servern och lägger in dem som användare på sidan."""
    u, e = _require_admin(request)
    if e:
        return e
    try:
        res = await plex.import_users(u["id"])
    except plex.PlexError as ex:
        return err(str(ex), 400)
    except Exception as ex:  # noqa: BLE001
        log.warning("Plex-import misslyckades: %s", ex)
        return err("Kunde inte hämta användarna från plex.tv.", 502)
    return ok({**res, "users": accounts.list_users()})


_DEFAULT_NAMES = {"plex": "Plex", "seerr": "Seerr", "radarr": "Radarr", "sonarr": "Sonarr", "tvdb": "TheTVDB", "imdb": "IMDb-data", "pfsense": "pfSense", "smtp": "E-post (SMTP)"}


def _missing(*names):
    """Vilka av inställningarna som saknas i containern (tomma eller inte satta)."""
    return [n for n in names if not os.environ.get(n, "").strip()]


@route("/api/local/admin/connections", methods=("GET",))
def admin_connections(request):
    """Vilka tjänster som är inställda (utan nycklar och lösenord)."""
    u, e = _require_admin(request)
    if e:
        return e
    rows = ([{"service": "plex", "name": "Plex", "url": config.PLEX_URL or None,
                "configured": bool(plex.PRIMARY.url and plex.PRIMARY.token), "settings": ["PLEX_URL", "PLEX_TOKEN"]},
               {"service": "plex2", "name": plex.SECOND.name, "default_name": plex.SECOND.name, "url": config.PLEX_URL_2 or None,
                "configured": bool(config.PLEX_URL_2 and config.PLEX_TOKEN_2), "optional": True,
                "settings": ["PLEX_URL_2", "PLEX_TOKEN_2"]},
               {"service": "seerr", "name": "Seerr", "url": config.SEERR_URL or None,
                "configured": bool(config.SEERR_URL and config.SEERR_API_KEY), "settings": ["SEERR_URL", "SEERR_API_KEY"]},
               {"service": "tvdb", "name": "TheTVDB", "url": tvdb.API, "configured": tvdb.configured(),
                "optional": True, "settings": ["TVDB_API_KEY", "TVDB_PIN"]},
               {"service": "imdb", "name": "IMDb-data", "url": imdb.BASE, "configured": imdb.ENABLED,
                "optional": True, "settings": ["IMDB"],
                "off_note": "Avstängt med IMDB=off. Ta bort raden eller sätt IMDB=on i Unraid och tryck Apply."},
               {"service": "radarr", "name": "Radarr", "url": config.RADARR_URL or None,
                "configured": arr.configured("radarr"), "optional": True,
                "settings": ["RADARR_URL", "RADARR_API_KEY"]},
               {"service": "sonarr", "name": "Sonarr", "url": config.SONARR_URL or None,
                "configured": arr.configured("sonarr"), "optional": True,
                "settings": ["SONARR_URL", "SONARR_API_KEY"]},
               {"service": "smtp", "name": "E-post (SMTP)", "url": (f"{config.SMTP_HOST}" if config.SMTP_HOST else None),
                "configured": mailer.configured(), "optional": True,
                "settings": ["SMTP_HOST", "SMTP_PORT", "SMTP_USERNAME", "SMTP_PASSWORD", "SMTP_FROM", "SMTP_SECURITY"]},
               {"service": "pfsense", "name": "pfSense", "url": config.PFSENSE_URL or None,
                "configured": pfsense.configured(), "optional": True,
                "settings": ["PFSENSE_URL", "PFSENSE_API_KEY"]},
              ] + [{"service": q["id"], "name": conncheck.qbit_name(q), "default_name": q["name"], "renamable": True,
                    "url": q["url"] or None, "configured": bool(q["url"]),
                    "optional": True, "settings": [f"{q['env']}_URL", f"{q['env']}_USERNAME", f"{q['env']}_PASSWORD"]}
                   for q in config.QBITTORRENTS])
    for row in rows:
        need = row["settings"][:1] if row["service"].startswith(("qbittorrent", "tvdb", "smtp")) else row["settings"][:2]
        if row["service"] == "imdb":
            need = []
        row["missing"] = _missing(*need)
        row["default_name"] = row.get("default_name") or _DEFAULT_NAMES.get(row["service"], row["name"])
        row["name"] = (db.get_meta(f"{row['service']}_name") or "").strip() or row["default_name"]
        row["renamable"] = True
    return ok(rows)


@route("/api/local/admin/connections/{service}/name", methods=("PUT",))
def admin_connection_name(request):
    """Byt visningsnamn på en anslutning (tomt = standardnamnet)."""
    u, e = _require_admin(request)
    if e:
        return e
    service = request.path_params["service"]
    if service not in ("plex", "plex2", "seerr", "radarr", "sonarr", "tvdb", "imdb", "pfsense", "smtp") and not any(q["id"] == service for q in config.QBITTORRENTS):
        return err("Okänd anslutning.", 404)
    name = " ".join(str((body_sync(request)).get("name") or "").split())[:40]
    db.set_meta(f"{service}_name", name)
    requests_view.invalidate()
    for st in requests_view._qbit.values():     # nytt qBittorrent-namn syns direkt på Requests
        st["at"] = 0
    return ok({"name": name or _DEFAULT_NAMES.get(service) or next(
        (q["name"] for q in config.QBITTORRENTS if q["id"] == service), service)})


@route("/api/local/admin/arr/{kind}", methods=("GET", "PUT"))
async def admin_arr_options(request):
    """Mapp (Root Folder) och kvalitetsprofil för önskningar från e-postkonton, hämtat från Radarr/Sonarr."""
    u, e = _require_admin(request)
    if e:
        return e
    kind = request.path_params["kind"]
    if kind not in ("radarr", "sonarr"):
        return err("Okänd tjänst.", 404)
    if request.method == "PUT":
        b = await body_json(request)
        try:
            opts = await arr.options(kind)
        except (arr.ArrError, httpx.HTTPError) as ex:
            return err(f"Kunde inte läsa från {arr.NAMES[kind]}: {ex}", 502)
        root, prof = (b.get("root") or "").strip(), str(b.get("profile") or "").strip()
        if root and root not in [f["path"] for f in opts["root_folders"]]:
            return err("Mappen finns inte i " + arr.NAMES[kind] + ".", 400)
        if prof and prof not in [str(p["id"]) for p in opts["profiles"]]:
            return err("Kvalitetsprofilen finns inte i " + arr.NAMES[kind] + ".", 400)
        arr.save_options(kind, root, prof)
        log.info("%s: mapp %s, profil %s (av %s)", arr.NAMES[kind], root or "standard", prof or "standard", u["username"])
    try:
        return ok(await arr.options(kind))
    except (arr.ArrError, httpx.HTTPError) as ex:
        return err(f"Kunde inte läsa från {arr.NAMES[kind]}: {ex}", 502)


@route("/api/local/admin/connections/{service}/test", methods=("POST",))
async def admin_connection_test(request):
    u, e = _require_admin(request)
    if e:
        return e
    svc = request.path_params["service"]
    fn = pfsense.test if svc == "pfsense" else mailer.test if svc == "smtp" else conncheck.get_test(svc)
    if not fn:
        return err("Okänd tjänst.", 404)
    if rate_limited(request, "conntest", 30, 60):
        return err("För många tester. Vänta en minut.", 429)
    try:
        return ok(await fn())
    except Exception as ex:  # noqa: BLE001
        log.warning("Anslutningstest %s: %s", request.path_params["service"], ex)
        return ok({"service": request.path_params["service"], "ok": False, "configured": True,
                   "message": f"Oväntat fel: {ex}", "details": [], "hint": None})


@route("/api/local/admin/settings/request-limit", methods=("PUT",))
async def admin_request_limit(request):
    """Standardgränsen för önskningar per 7 dagar (alla utom admins som inte har en egen gräns)."""
    u, e = _require_admin(request)
    if e:
        return e
    b = await body_json(request)
    accounts.set_default_limit(b.get("limit"))
    log.info("Standardgräns för önskningar: %s (av %s)", accounts.default_limit(), u["username"])
    return ok({"limit": accounts.default_limit(), "users": accounts.list_users()})


@route("/api/local/admin/users/{uid:int}", methods=("PATCH", "DELETE"))
async def admin_user(request):
    u, e = _require_admin(request)
    if e:
        return e
    uid = request.path_params["uid"]
    try:
        if request.method == "DELETE":
            accounts.delete(uid, u["id"])
        else:
            b = await body_json(request)
            if b.get("email") and blocklist.check_email(b.get("email")):
                return err("E-postadressen är blockerad. Ta bort blockeringen under Blockerat först.", 400)
            await asyncio.to_thread(accounts.update, uid, b.get("name"), b.get("email"), b.get("password") or None,
                                    b["sections"] if "sections" in b else "keep",
                                    b.get("disabled") if "disabled" in b else None,
                                    bool(b["is_admin"]) if "is_admin" in b else None, u["id"],
                                    b["requests"] if isinstance(b.get("requests"), dict) else None,
                                    bool(b["site_perms"]) if "site_perms" in b else None)
            if "torrent" in b:
                accounts.set_torrent(uid, bool(b["torrent"]))
            if "plex_coll" in b:
                plexcoll.set_perm(uid, bool(b["plex_coll"]))
            if "req_limit" in b:            # None = standardgränsen, annars 0–100 (0 = obegränsat)
                accounts.set_req_limit(uid, b["req_limit"])
    except accounts.AccountError as ex:
        return err(str(ex), 400)
    return ok({"users": accounts.list_users()})


def _session_json(row, current):
    return {"id": row["sid"], "current": row["sid"] == current, "device": security.device(row["user_agent"]),
            "ip": row["ip"], "created_at": row["created_at"], "last_used": row["last_used"]}


@route("/api/local/account/tour", methods=("POST",))
def local_account_tour(request):
    """Välkomstguiden: markera som sedd (eller osedd, så att den visas igen)."""
    u, e = require_user(request)
    if e:
        return e
    seen = bool((body_sync(request)).get("seen", True))
    conn = db.connect()
    conn.execute("UPDATE users SET tour_seen=? WHERE id=?", (1 if seen else 0, u["id"]))
    conn.commit()
    return ok({"tour_seen": seen})


@route("/api/local/account", methods=("GET",))
def account_get(request):
    """Mitt konto: inloggade enheter och senaste inloggningar."""
    u, e = require_user(request)
    if e:
        return e
    cur = auth.current_sid(request)
    evs = [{"at": x["at"], "ok": bool(x["ok"]), "method": x["method"], "ip": x["ip"],
            "device": security.device(x["user_agent"]), "reason": x["reason"]}
           for x in security.events(10, user_id=u["id"])]
    return ok({"user": auth.user_json(u), "can_change_password": accounts.is_local(u),
               "mfa": {"mode": mfa.mode(), "on": mfa.user_enabled(u), "mail": mailer.configured(), "email": u["email"],
                       "local": accounts.is_local(u)} if accounts.is_local(u) else None,
               "min_password": security.MIN_PASSWORD,
               "admin_access": _admin_access(request) if u["is_admin"] else None,
               "sessions": [_session_json(r, cur) for r in auth.list_sessions(u["id"])], "events": evs})


@route("/api/local/account/mfa", methods=("PUT",))
def account_mfa(request):
    """Slå på/av kod via e-post vid inloggning (e-postkonton, när administratören låter var och en välja)."""
    u, e = require_user(request)
    if e:
        return e
    if not accounts.is_local(u):
        return err("Plex-konton ställer in tvåstegsverifiering hos Plex.", 400)
    b = body_sync(request)
    on = bool(b.get("on"))
    m = mfa.mode()
    if m != "optional":
        return err("Administratören har " + ("gjort koden obligatorisk." if m == "required" else "stängt av inloggningskoder."), 400)
    if on and not mailer.configured():
        return err("E-post är inte inställt på servern än.", 400)
    mfa.set_user(u["id"], on)
    security.log_event(request, "email", True, user_id=u["id"], ident=u["email"],
                       reason="slog på inloggningskod" if on else "stängde av inloggningskod")
    row = db.connect().execute("SELECT * FROM users WHERE id=?", (u["id"],)).fetchone()
    return ok({"mfa": {"mode": m, "on": mfa.user_enabled(row), "mail": mailer.configured(), "email": row["email"], "local": True}})


@route("/api/local/admin/mfa", methods=("GET", "PUT"))
def admin_mfa(request):
    """Läge för inloggningskod för e-postkonton: off / optional / required."""
    u, e = _require_admin(request)
    if e:
        return e
    if request.method == "PUT":
        b = body_sync(request)
        try:
            mfa.set_mode(str(b.get("mode") or ""))
        except ValueError:
            return err("Okänt läge.", 400)
    return ok({"mode": mfa.mode(), "mail": mailer.configured(), **mfa.stats()})


@route("/api/local/account/password", methods=("POST",))
async def account_password(request):
    u, e = require_user(request)
    if e:
        return e
    if rate_limited(request, "pwchange", 10, 300):
        return err("För många försök. Vänta några minuter.", 429)
    b = await body_json(request)
    try:
        await asyncio.to_thread(accounts.change_own_password, u, str(b.get("current") or ""), str(b.get("new") or ""))
    except accounts.AccountError as ex:
        return err(str(ex), 400)
    # Logga ut alla andra enheter; den här fortsätter vara inloggad. Betrodda enheter får ange koden igen.
    auth.revoke_all(u["id"], keep_sid=auth.current_sid(request))
    mfa.forget(u["id"])
    security.log_event(request, "email", True, user_id=u["id"], ident=u["email"], reason="bytte lösenord")
    return ok({"ok": True})


@route("/api/local/account/sessions/{sid}", methods=("DELETE",))
def account_session_delete(request):
    u, e = require_user(request)
    if e:
        return e
    sid = request.path_params["sid"]
    if sid == "others":
        auth.revoke_all(u["id"], keep_sid=auth.current_sid(request))
    elif not auth.revoke_session(u["id"], sid):
        return err("Sessionen finns inte.", 404)
    return ok({"sessions": [_session_json(r, auth.current_sid(request)) for r in auth.list_sessions(u["id"])]})


@route("/api/local/admin/logins", methods=("GET",))
def admin_logins(request):
    u, e = _require_admin(request)
    if e:
        return e
    failed = request.query_params.get("failed") == "1"
    return ok([{"at": x["at"], "ok": bool(x["ok"]), "method": x["method"], "ident": x["ident"],
                "name": x["username"], "ip": x["ip"], "device": security.device(x["user_agent"]), "reason": x["reason"],
                "ip_protected": blocklist.is_protected(x["ip"]) if x["ip"] else True,
                "ip_blocked": bool(blocklist.check_ip(x["ip"])),
                "email_blocked": bool(blocklist.check_email(x["ident"])) if "@" in (x["ident"] or "") else False}
               for x in security.events(150, failed_only=failed)])


def _block_json(r):
    return {"id": r["id"], "kind": r["kind"], "value": r["value"], "reason": r["reason"], "created_at": r["created_at"],
            "by": r["created_by_name"], "expires_at": r["expires_at"], "hits": r["hits"] or 0,
            "last_hit": r["last_hit"], "active": r["active"]}


def _pf_json():
    st = pfsense.status() if pfsense.configured() else {}
    return {"configured": pfsense.configured(), "alias": config.PFSENSE_ALIAS, "ok": st.get("ok"),
            "error": st.get("error"), "at": st.get("at"), "count": st.get("count")}


@route("/api/local/admin/blocks/sync", methods=("POST",))
async def admin_blocks_sync(request):
    u, e = _alerts_admin(request)
    if e:
        return e
    if not pfsense.configured():
        return err("pfSense är inte inställt (PFSENSE_URL och PFSENSE_API_KEY).", 400)
    await pfsense.sync()
    return ok({"pfsense": _pf_json()})


@route("/api/local/admin/blocks", methods=("GET", "POST"))
def admin_blocks(request):
    """Blockerade IP-adresser, nät och e-postadresser. POST {value, days (0 = för alltid), reason}."""
    u, e = _alerts_admin(request)
    if e:
        return e
    my_ip = _client_ip(request)
    if request.method == "POST":
        b = body_sync(request)
        try:
            kind, val = blocklist.add(b.get("value"), b.get("reason"), b.get("days"), u, my_ip)
        except ValueError as ex:
            return err(str(ex), 400)
        log.warning("%s blockerade %s %s", u["username"], kind, val)
        if kind != "email":
            pfsense.sync_bg()
        if kind == "email":   # logga ut konton med adressen direkt
            for r in db.connect().execute("SELECT id FROM users WHERE lower(email)=?", (val,)).fetchall():
                auth.revoke_all(r["id"])
    return ok({"blocks": [_block_json(r) for r in blocklist.list_all()], "my_ip": my_ip,
               "my_ip_protected": blocklist.is_protected(my_ip), "pfsense": _pf_json()})


@route("/api/local/admin/blocks/{bid:int}", methods=("DELETE",))
def admin_block_delete(request):
    u, e = _alerts_admin(request)
    if e:
        return e
    if not blocklist.remove(request.path_params["bid"]):
        return err("Blockeringen finns inte.", 404)
    pfsense.sync_bg()
    return ok({"blocks": [_block_json(r) for r in blocklist.list_all()], "my_ip": _client_ip(request),
               "my_ip_protected": blocklist.is_protected(_client_ip(request)), "pfsense": _pf_json()})


ACTIVE_WINDOW = 5 * 60   # "aktiv just nu" = anrop de senaste 5 minuterna


def _page_title(path):
    """Titeln för en film- eller seriesida (/movies/603-the-matrix eller /movies/1000000047)."""
    m = re.match(r"^/(?:ka/)?movies/(\d+)", path or "")
    if not m:
        return None
    r = db.connect().execute("SELECT title, year FROM movies WHERE id=?", (int(m.group(1)),)).fetchone()
    return (r["title"] + (f" ({r['year']})" if r["year"] else "")) if r else None


def _online():
    """Alla inloggade enheter (giltiga sessioner) med användare, senaste aktivitet och vad som spelas."""
    now = int(time.time())
    conn = db.connect()
    rows = conn.execute("""SELECT r.sid, r.user_id, MIN(r.created_at) created_at, MAX(r.last_used) last_used, r.ip, r.user_agent,
               u.username, u.email, u.auth, u.is_admin
        FROM refresh_tokens r JOIN users u ON u.id=r.user_id
        WHERE r.expires>=? AND COALESCE(r.last_used,0)>=? - (CASE WHEN COALESCE(r.remember,1)=1 THEN ? ELSE ? END)
          AND r.sid IS NOT NULL
        GROUP BY r.sid""", (now, now, auth.IDLE_TTL, auth.SHORT_IDLE)).fetchall()
    playing = {}
    for p in player.now_playing():
        playing.setdefault(p["user_id"], []).append(p)
    out = []
    for r in rows:
        seen, path = auth.SEEN.get(r["sid"], (None, None))
        last = max(seen or 0, r["last_used"] or 0)
        out.append({"sid": r["sid"], "user_id": r["user_id"], "name": r["username"] or r["email"],
                    "auth": r["auth"] or "plex", "is_admin": bool(r["is_admin"]), "ip": r["ip"],
                    "device": security.device(r["user_agent"]), "created_at": r["created_at"], "last_seen": last,
                    "page": path if path and path not in ("/plex-login",) else None,
                    "page_title": _page_title(path),
                    "active": last >= now - ACTIVE_WINDOW})
    out.sort(key=lambda x: -x["last_seen"])
    active_users = {x["user_id"] for x in out if x["active"]} | set(playing)
    return {"sessions": out, "playing": [dict(p, name=next((x["name"] for x in out if x["user_id"] == uid), None)
                                              or (conn.execute("SELECT username FROM users WHERE id=?", (uid,)).fetchone() or [None])[0])
                                         for uid, ps in playing.items() for p in ps],
            "active_users": len(active_users), "logged_in_users": len({x["user_id"] for x in out}),
            "active_window": ACTIVE_WINDOW}


@route("/api/local/admin/online", methods=("GET",))
def admin_online(request):
    u, e = _require_admin(request)
    if e:
        return e
    return ok(dict(_online(), current_sid=auth.current_sid(request)))


@route("/api/local/admin/sessions/{sid}", methods=("DELETE",))
def admin_session_delete(request):
    u, e = _require_admin(request)
    if e:
        return e
    sid = request.path_params["sid"]
    if sid == auth.current_sid(request):
        return err("Det är din egen session. Logga ut via menyn i stället.", 400)
    conn = db.connect()
    conn.execute("DELETE FROM refresh_tokens WHERE sid=?", (sid,))
    conn.commit()
    auth.SEEN.pop(sid, None)
    return ok(dict(_online(), current_sid=auth.current_sid(request)))


@route("/api/local/admin/users/{uid:int}/news", methods=("POST",))
def admin_user_news(request):
    """Admin slår på/av veckobrevet med e-post för ett konto {email: bool}. Räknas som att personen svarat på bannern."""
    u, e = _require_admin(request)
    if e:
        return e
    uid = request.path_params["uid"]
    row = db.connect().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if not row:
        return err("Kontot finns inte.", 404)
    b = body_sync(request)
    on = bool(b.get("email"))
    if on and not row["email"]:
        return err("Kontot har ingen e-postadress.", 400)
    newsletter.save(uid, email=on, prompted=True)
    return ok({"users": accounts.list_users()})


@route("/api/local/admin/users/{uid:int}/tour", methods=("POST",))
def admin_user_tour(request):
    """Admin: visa välkomstguiden för en användare vid nästa inloggning (eller inte alls). Den finns kvar i profilmenyn."""
    u, e = _require_admin(request)
    if e:
        return e
    uid = request.path_params["uid"]
    show = bool((body_sync(request)).get("show"))
    conn = db.connect()
    if not conn.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone():
        return err("Användaren finns inte.", 404)
    conn.execute("UPDATE users SET tour_seen=? WHERE id=?", (0 if show else 1, uid))
    conn.commit()
    return ok({"users": accounts.list_users()})


@route("/api/local/admin/users/{uid:int}/logout", methods=("POST",))
def admin_user_logout(request):
    u, e = _require_admin(request)
    if e:
        return e
    uid = request.path_params["uid"]
    auth.revoke_all(uid, keep_sid=auth.current_sid(request) if uid == u["id"] else None)
    mfa.forget(uid)
    return ok({"users": accounts.list_users()})


@route("/api/local/admin/users/{uid:int}/block", methods=("POST",))
def admin_user_block(request):
    """Blockera/avblockera ett konto (Plex eller e-post). Blockerad = utloggad överallt och kan inte logga in."""
    u, e = _require_admin(request)
    if e:
        return e
    uid = request.path_params["uid"]
    b = body_sync(request)
    block = bool(b.get("blocked"))
    conn = db.connect()
    row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if not row:
        return err("Kontot finns inte.", 404)
    if block and uid == u["id"]:
        return err("Du kan inte blockera ditt eget konto.", 400)
    if block and row["plex_owner"]:
        return err("Plex-serverns ägare kan inte blockeras.", 400)
    if block:
        conn.execute("UPDATE users SET blocked=1, blocked_at=?, blocked_reason=? WHERE id=?",
                     (int(time.time()), str(b.get("reason") or "")[:200] or None, uid))
        conn.execute("DELETE FROM refresh_tokens WHERE user_id=?", (uid,))
    else:
        conn.execute("UPDATE users SET blocked=0, blocked_at=NULL, blocked_reason=NULL, disabled=CASE WHEN auth='local' THEN 0 ELSE disabled END WHERE id=?", (uid,))
        if row["email"]:
            security.clear_failures(row["email"])
    conn.commit()
    log.warning("Admin %s %s %s", u["username"], "blockerade" if block else "avblockerade", row["username"])
    return ok({"users": accounts.list_users(), "alerts": security.alerts()})


def _alerts_admin(request):
    """Varningarna visas för admin var de än är (åtgärderna kräver fortfarande ADMIN_NETWORKS)."""
    u, e = require_user(request)
    if e:
        return None, e
    if not u["is_admin"]:
        return None, err("Bara administratören kan göra det här.", 403)
    return u, None


@route("/api/local/admin/alerts", methods=("GET",))
def admin_alerts(request):
    u, e = _alerts_admin(request)
    if e:
        return e
    hist = request.query_params.get("all") == "1"
    return ok({"alerts": security.alerts(include_dismissed=hist, limit=100 if hist else 30),
               "admin_here": admin_here(request), "me": u["id"]})


@route("/api/local/admin/alerts/dismiss", methods=("POST",))
def admin_alerts_dismiss(request):
    """Stäng en varning ({id}) eller alla ({all: true})."""
    u, e = _alerts_admin(request)
    if e:
        return e
    b = body_sync(request)
    conn = db.connect()
    now = int(time.time())
    if b.get("all"):
        conn.execute("UPDATE admin_alerts SET dismissed_at=?, dismissed_by=? WHERE dismissed_at IS NULL", (now, u["id"]))
    else:
        conn.execute("UPDATE admin_alerts SET dismissed_at=?, dismissed_by=? WHERE id=? AND dismissed_at IS NULL",
                     (now, u["id"], int(b.get("id") or 0)))
    conn.commit()
    return ok({"alerts": security.alerts()})


@route("/sw.js", methods=("GET",))
async def service_worker(request):
    """Service worker för push-notiser (ligger i roten så att den gäller hela sidan; fångar inga sidanrop)."""
    return send_file(request, os.path.join(LOCAL, "sw.js"), media_type="application/javascript",
                     headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


def _push_info(u):
    rows = db.connect().execute("SELECT endpoint, user_agent, created_at, last_ok FROM push_subs WHERE user_id=? ORDER BY created_at",
                                (u["id"],)).fetchall()
    return {"public_key": webpush.public_key(), "notify_ready": bool(u["notify_ready"] if "notify_ready" in u.keys() else 1),
            "devices": [{"endpoint": r["endpoint"], "device": security.device(r["user_agent"]),
                         "created_at": r["created_at"], "last_ok": r["last_ok"]} for r in rows]}


async def _push_subscribe(request, u):
    """Slå på (POST {endpoint, keys:{p256dh, auth}}) eller av (DELETE {endpoint}) push på en enhet."""
    b = await body_json(request)
    ep = str(b.get("endpoint") or "")
    if not ep.startswith("https://") or len(ep) > 1000:
        return err("Ogiltig prenumeration.", 400)
    conn = db.connect()
    if request.method == "DELETE":
        conn.execute("DELETE FROM push_subs WHERE endpoint=? AND user_id=?", (ep, u["id"]))
    else:
        webpush.remember_origin(b.get("origin"))
        keys = b.get("keys") or {}
        p256, au = str(keys.get("p256dh") or ""), str(keys.get("auth") or "")
        try:
            if len(webpush.unb64u(p256)) != 65 or len(webpush.unb64u(au)) != 16:
                raise ValueError
        except ValueError:
            return err("Ogiltig prenumeration.", 400)
        if conn.execute("SELECT COUNT(*) FROM push_subs WHERE user_id=?", (u["id"],)).fetchone()[0] >= 20:
            return err("Du har redan notiser på många enheter. Ta bort någon först.", 400)
        conn.execute("""INSERT INTO push_subs(endpoint,user_id,p256dh,auth,user_agent,created_at) VALUES(?,?,?,?,?,?)
                        ON CONFLICT(endpoint) DO UPDATE SET user_id=excluded.user_id, p256dh=excluded.p256dh,
                        auth=excluded.auth, user_agent=excluded.user_agent""",
                     (ep, u["id"], p256, au, (request.headers.get("user-agent") or "")[:300], int(time.time())))
    conn.commit()
    return ok(_push_info(u))


@route("/api/local/admin/push", methods=("GET",))
def admin_push_info(request):
    """VAPID-nyckeln och vilka enheter som får push (för admin)."""
    u, e = _alerts_admin(request)
    if e:
        return e
    return ok(_push_info(u))


@route("/api/local/admin/push/subscribe", methods=("POST", "DELETE"))
async def admin_push_subscribe(request):
    u, e = _alerts_admin(request)
    if e:
        return e
    return await _push_subscribe(request, u)


@route("/api/local/push", methods=("GET", "PUT"))
def user_push_info(request):
    """Alla användare: enheter med notiser och om man vill ha notis när önskningar finns i Plex (PUT {notify_ready})."""
    u, e = require_user(request)
    if e:
        return e
    if request.method == "PUT":
        b = body_sync(request)
        conn = db.connect()
        conn.execute("UPDATE users SET notify_ready=? WHERE id=?", (1 if b.get("notify_ready") else 0, u["id"]))
        conn.commit()
        u = conn.execute("SELECT * FROM users WHERE id=?", (u["id"],)).fetchone()
    return ok(_push_info(u))


@route("/api/local/push/subscribe", methods=("POST", "DELETE"))
async def user_push_subscribe(request):
    u, e = require_user(request)
    if e:
        return e
    return await _push_subscribe(request, u)


@route("/api/local/push/test", methods=("POST",))
async def user_push_test(request):
    u, e = require_user(request)
    if e:
        return e
    if rate_limited(request, "pushtest", 5, 300):
        return err("Vänta en stund innan du provar igen.", 429)
    b = await body_json(request)
    webpush.remember_origin(b.get("origin"))
    n = await webpush.notify_users([u["id"]], "Filmkväll", "Testnotis – notiserna fungerar 🎉", "/konto", "filmkvall-test")
    return ok({"sent": n})


@route("/api/local/admin/push/test", methods=("POST",))
async def admin_push_test(request):
    u, e = _alerts_admin(request)
    if e:
        return e
    b = await body_json(request)
    webpush.remember_origin(b.get("origin"))
    errors = []
    n = await webpush.notify_admins("Filmkväll", "Testnotis – push-notiserna fungerar 🎉", "/anvandare#varningar",
                                    "filmkvall-test", errors=errors)
    return ok({"sent": n, "errors": errors, "subject": webpush.subject()})


@route("/api/local/admin/users/{uid:int}/unlock", methods=("POST",))
def admin_user_unlock(request):
    u, e = _require_admin(request)
    if e:
        return e
    row = db.connect().execute("SELECT email FROM users WHERE id=?", (request.path_params["uid"],)).fetchone()
    if row and row["email"]:
        security.clear_failures(row["email"])
    return ok({"users": accounts.list_users(), "alerts": security.alerts()})


@route("/robots.txt", methods=("GET",))
async def robots_txt(request):
    """Be alla sökmotorer att låta bli hela sidan."""
    return PlainTextResponse("User-agent: *\nDisallow: /\n", headers={"Cache-Control": "public, max-age=3600"})


@route("/healthz", methods=("GET", "HEAD", "OPTIONS"))
async def healthz(request):
    """Hälsokontroll för HAProxy m.fl.: svarar 200 på GET, HEAD och OPTIONS utan inloggning."""
    return PlainTextResponse("ok", headers={"Cache-Control": "no-store"})


_LOGIN_ART = {"at": 0, "items": []}


@route("/api/local/login-art", methods=("GET",))
def local_login_art(request):
    """Bakgrundsbilder till inloggningssidan: kända filmer från TMDB-katalogen (inte från Plex-biblioteket,
    så att sidan inte avslöjar vad som finns på servern för den som inte är inloggad)."""
    if time.time() - _LOGIN_ART["at"] > 3600 or not _LOGIN_ART["items"]:
        rows = db.connect().execute("""
            SELECT title, year, backdrop_path FROM movies
            WHERE backdrop_path IS NOT NULL AND COALESCE(media_type, 'movie') = 'movie'
              AND vote_count > 3000 AND vote_average >= 6.5
            ORDER BY popularity DESC LIMIT 60""").fetchall()
        _LOGIN_ART["items"] = [{"title": r["title"], "year": r["year"], "backdrop": r["backdrop_path"]} for r in rows]
        _LOGIN_ART["at"] = time.time()
    items = random.sample(_LOGIN_ART["items"], min(6, len(_LOGIN_ART["items"])))
    return JSONResponse(items, headers={"Cache-Control": "no-store"})


@route("/api/local/session", methods=("GET",))
async def local_session_get(request):
    """Inloggningssidan: finns en giltig sessionscookie får webbläsaren nya tokens (ingen ny Plex-inloggning)."""
    uid, sid = auth.verify_session(request.cookies.get(auth.SESSION_COOKIE))
    user = auth._active_user(uid) if uid and auth.session_alive(uid, sid) else None
    if not user:
        return err("Inte inloggad.", 401)
    if not await plex.reverify_user(user):
        resp = err("Kontot är avstängt." if accounts.is_local(user)
                   else "Ditt Plex-konto har inte längre tillgång till servern.", 401)
        auth.clear_session_cookie(resp)
        return resp
    tokens = auth.issue_tokens(user["id"], request, sid=sid)
    resp = ok({"status": "ok", **tokens, "user": auth.user_json(user),
               "must_change_password": bool(user["must_change_password"])})
    auth.set_session_cookie(resp, request, user["id"], tokens["session_id"])
    return resp


@route("/api/local/session", methods=("POST",))
def local_session_post(request):
    """Inloggad med token men saknar cookie (t.ex. efter uppdatering): sätt sessionscookien."""
    u = current_user(request)
    if not u:
        return err("Inte inloggad.", 401)
    resp = ok({"status": "ok", "must_change_password": bool(u["must_change_password"])})
    auth.set_session_cookie(resp, request, u["id"], auth.current_sid(request))
    return resp


@route("/api/v1/auth/login", methods=("POST",))
@route("/api/v1/auth/register", methods=("POST",))
def auth_login_disabled(request):
    return err("Logga in med Plex på /plex-login", 400)


PIN_COOKIE = "fd_pin"
_used_pins = {}    # pin-id -> när den användes (glöms efter en timme)
_rate = {}


def _client_ip(request):
    return request.client.host if request.client else "?"


_RATE_MAX_KEYS = 20000


def rate_limited(request, bucket, limit, per_seconds):
    """Begränsning per IP-adress (IPv6 per /64): högst `limit` anrop per `per_seconds`.
    Listan rensas bara på gamla poster – den nollställs aldrig i klump, så många adresser kan inte
    användas för att tömma den. Spärrarna för inloggning sparas dessutom i databasen (security.py)."""
    now = time.time()
    key = (bucket, security.net_of(_client_ip(request)))
    _, old = _rate.get(key, (per_seconds, []))
    hits = [t for t in old if now - t < per_seconds]
    hits.append(now)
    _rate[key] = (per_seconds, hits)
    if len(_rate) > _RATE_MAX_KEYS:
        _prune_rate(now)
    return len(hits) > limit


def _prune_rate(now):
    for k in [k for k, (win, h) in _rate.items() if not h or now - h[-1] >= win]:
        _rate.pop(k, None)
    if len(_rate) > _RATE_MAX_KEYS:
        # Fortfarande fullt: släpp adresserna med minst antal anrop först (de är längst från sin gräns), så att
        # en flod av nya adresser inte kan nollställa den som redan är nära gränsen
        for k, _ in sorted(_rate.items(), key=lambda kv: (len(kv[1][1]), kv[1][1][-1]))[:len(_rate) - _RATE_MAX_KEYS // 2]:
            _rate.pop(k, None)


def _pin_sig(pin_id):
    import hashlib
    import hmac as _hmac
    return _hmac.new(config.secret_key().encode(), f"pin:{pin_id}".encode(), hashlib.sha256).hexdigest()


@route("/api/local/plex/pin", methods=("POST",))
async def plex_pin(request):
    if rate_limited(request, "pin", 10, 300):
        return err("För många inloggningsförsök. Vänta några minuter.", 429)
    try:
        pin = await plex.create_pin()
    except Exception as e:  # noqa: BLE001
        log.warning("Plex PIN: %s", e)
        return err("Kunde inte nå plex.tv.", 502)
    # PIN:en knyts till den här webbläsaren – ingen annan kan hämta inloggningen
    resp = ok(pin)
    secure = auth.cookie_secure(request)
    resp.set_cookie(PIN_COOKIE, f"{pin['id']}.{_pin_sig(pin['id'])}", max_age=900, httponly=True,
                    samesite="lax", secure=secure, path="/")
    return resp


@route("/api/local/plex/pin/{pin_id:int}", methods=("GET",))
async def plex_pin_check(request):
    pin_id = request.path_params["pin_id"]
    if rate_limited(request, "pincheck", 240, 300):
        return err("För många försök. Vänta några minuter.", 429)
    cookie = request.cookies.get(PIN_COOKIE, "")
    import hmac as _hmac
    if cookie != f"{pin_id}.{_pin_sig(pin_id)}" or not _hmac.compare_digest(cookie, f"{pin_id}.{_pin_sig(pin_id)}") \
            or pin_id in _used_pins:
        return err("Inloggningen hör inte till den här webbläsaren. Starta om inloggningen.", 403)
    try:
        token = await plex.check_pin(pin_id)
        if not token:
            return ok({"status": "waiting"})
        user_id = await plex.login_with_token(token)
    except plex.PlexError as e:
        security.log_event(request, "plex", False, reason=str(e)[:120])
        return err(str(e), 403)
    except Exception as e:  # noqa: BLE001
        log.warning("Plex-inloggning: %s", e)
        return err("Något gick fel vid Plex-inloggningen.", 502)
    now_ = time.time()
    for k in [k for k, t in _used_pins.items() if now_ - t > 3600]:
        _used_pins.pop(k, None)
    _used_pins[pin_id] = now_
    brow = db.connect().execute("SELECT username, blocked, email FROM users WHERE id=?", (user_id,)).fetchone()
    bid = blocklist.check_email(brow["email"]) if brow else None
    if bid:
        blocklist.hit(bid)
        security.log_event(request, "plex", False, user_id=user_id, ident=brow["username"], reason="blockerad e-postadress")
        return err("Inloggningen är blockerad på Filmkväll. Kontakta administratören.", 403)
    if brow and brow["blocked"]:
        security.log_event(request, "plex", False, user_id=user_id, ident=brow["username"], reason="blockerat")
        security.add_alert("blocked_attempt", user_id=user_id, ident=brow["username"], request=request, dedupe=3600,
                           detail="via Plex")
        return err("Ditt konto är blockerat på Filmkväll. Kontakta administratören.", 403)
    asyncio.create_task(_safe(plex.sync_watched(user_id)))
    tokens = auth.issue_tokens(user_id, request, remember=request.query_params.get("remember") != "0")
    user = db.connect().execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    security.log_event(request, "plex", True, user_id=user_id, ident=user["username"])
    resp = ok({"status": "ok", **tokens, "user": auth.user_json(user)})
    auth.set_session_cookie(resp, request, user_id, tokens["session_id"])
    resp.delete_cookie(PIN_COOKIE, path="/")
    return resp


async def _safe(coro):
    try:
        await coro
    except Exception as e:  # noqa: BLE001
        log.warning("Bakgrundsjobb misslyckades: %s", e)


# ------------------------------------------------------------------ filmer

def _movie_row(mid):
    return db.connect().execute("SELECT * FROM movies WHERE id=?", (mid,)).fetchone()


@route("/api/v1/movies/advanced-search/", methods=("GET", "POST"))
@route("/api/v1/movies/advanced-search", methods=("GET", "POST"))
@route("/api/v1/movies/", methods=("GET",))
@route("/api/v1/movies", methods=("GET",))
@route("/api/v1/movies/simple/", methods=("GET",))
async def movies_search(request):
    body = await body_json(request) if request.method == "POST" else {}
    q = (request.query_params.get("q") or request.query_params.get("query") or
         (body.get("query") if isinstance(body, dict) else "") or "").strip()
    if len(q) >= 2:
        try:
            await asyncio.wait_for(asyncio.shield(bg.run_isolated(tmdb_import.search_and_import, q)), timeout=8)
        except Exception as ex:  # noqa: BLE001
            log.info("TMDB-sökning för %r misslyckades: %s", q, ex)
    p = merged_params(request, body)
    _apply_media(request, p)
    return ok(await bg.run_db(lambda: search(p, uid(request))))


@route("/api/v1/movies/advanced-search/count", methods=("GET", "POST"))
def movies_count(request):
    body = body_sync(request) if request.method == "POST" else {}
    p = merged_params(request, body)
    p["page_size"] = 1
    p["light"] = "1"
    _apply_media(request, p)
    r = search(p, uid(request))
    return ok({"total": r["total"], "count": r["total"]})


@route("/api/v1/movies/{mid:int}", methods=("GET",))
def movie_get(request):
    row = _movie_row(request.path_params["mid"])
    if not row:
        return err("The requested resource was not found.", 404)
    return ok(movie_detail(row, UserState(uid(request))))


def similar_rows(mid, limit=24):
    conn = db.connect()
    return conn.execute("""
        WITH kw AS (SELECT keyword_id FROM movie_keywords WHERE movie_id=:m),
             g AS (SELECT j.value v FROM movies, json_each(movies.genres) j WHERE movies.id=:m),
             ppl AS (SELECT person_id FROM movie_people WHERE movie_id=:m AND role IN ('director','writer'))
        SELECT m.*,
          (SELECT COUNT(*) FROM movie_keywords mk WHERE mk.movie_id=m.id AND mk.keyword_id IN (SELECT keyword_id FROM kw)) * 3
          + (SELECT COUNT(*) FROM json_each(m.genres) j WHERE j.value IN (SELECT v FROM g)) * 2
          + (SELECT COUNT(*) FROM movie_people mp WHERE mp.movie_id=m.id AND mp.person_id IN (SELECT person_id FROM ppl)) * 4
          + COALESCE(m.vote_average, 0) * 0.3 AS score
        FROM movies m
        WHERE m.id != :m AND m.id IN (SELECT movie_id FROM movie_keywords WHERE keyword_id IN (SELECT keyword_id FROM kw)
                                       UNION SELECT movie_id FROM movie_people WHERE person_id IN (SELECT person_id FROM ppl))
        ORDER BY score DESC LIMIT :lim""", {"m": mid, "lim": limit}).fetchall()


@route("/api/v1/movies/{mid:int}/similar", methods=("GET",))
@route("/api/v1/movies/{mid:int}/similar/", methods=("GET",))
@route("/api/v1/movies/{mid:int}/similar-movies", methods=("GET",))
def movie_similar(request):
    mid = request.path_params["mid"]
    st = UserState(uid(request))
    limit = int(request.query_params.get("limit") or request.query_params.get("page_size") or 24)
    movies = [dict(movie_card(r, st), similarity=round(r["score"], 1)) for r in similar_rows(mid, limit)]
    return ok({"movies": movies, "items": movies, "total": len(movies), "is_fallback": False})


# ------------------------------------------------------------------ Movie Quote Quiz (Upptäck)
# Frågor: repliker från Wikiquote, TMDB-taglines och handlingen (titeln bortmaskad).
# Rätt svar skickas krypterat i förväg ("reveal pack") och låses upp med nyckeln från /answer.
_QUIZ = {}  # token -> besvarad (bara för att inte ge poäng två gånger)


def _quiz_secret():
    sec = db.get_meta("quiz_secret")
    if not sec:
        sec = os.urandom(32).hex()
        db.set_meta("quiz_secret", sec)
    return bytes.fromhex(sec)


def _quiz_token(mid):
    """Frågan bärs helt i token (krypterat film-id + tid), så den överlever omstarter och kräver inget minne."""
    import hmac
    nonce = os.urandom(12) + int(time.time()).to_bytes(5, "big")
    pad = hmac.new(_quiz_secret(), nonce + b"m", "sha256").digest()[:8]
    enc = bytes(a ^ b for a, b in zip(int(mid).to_bytes(8, "big"), pad))
    mac = hmac.new(_quiz_secret(), nonce + enc, "sha256").digest()[:8]
    return _b64u(nonce + enc + mac)


def _quiz_open(token):
    """-> (movie_id, nyckel) eller None."""
    import base64, hmac
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    except (ValueError, TypeError):
        return None
    if len(raw) != 33:
        return None
    nonce, enc, mac = raw[:17], raw[17:25], raw[25:]
    if not hmac.compare_digest(mac, hmac.new(_quiz_secret(), nonce + enc, "sha256").digest()[:8]):
        return None
    if time.time() - int.from_bytes(nonce[12:], "big") > 86400:
        return None
    pad = hmac.new(_quiz_secret(), nonce + b"m", "sha256").digest()[:8]
    mid = int.from_bytes(bytes(a ^ b for a, b in zip(enc, pad)), "big")
    return mid, hmac.new(_quiz_secret(), nonce + b"k", "sha256").digest()
_QUIZ_LABEL = {"quote": "Citat", "tagline": "Tagline", "plot": "Handling"}


def _quiz_pool_sql():
    return "COALESCE(m.media_type,'movie')='movie' AND m.vote_count >= 300 AND m.poster_path IS NOT NULL"


_MASK_SKIP = {"himself", "herself", "themselves", "voice", "uncredited", "collection", "the", "and", "young", "older",
              "little", "doctor", "officer", "agent", "captain", "detective", "father", "mother", "narrator", "self"}


def _mask_words(text, words, ci, minlen=4):
    words = {re.sub(r"['’]s$", "", w).strip("'-") for w in words}
    for w in sorted(words, key=len, reverse=True):
        if len(w) >= minlen and w.lower() not in _MASK_SKIP:
            text = re.sub(r"(?<![\w-])%s(?:['’]s)?(?![\w-])" % re.escape(w), "___", text, flags=re.I if ci else 0)
    return text


def _mask_title(text, title):
    return _mask_words(text, re.findall(r"[A-Za-zÀ-ÿ0-9'-]+", title or ""), True)


def _mask_names(text, row):
    """Dölj titel, filmserie samt rollfigurers och skådespelares namn så att frågan inte avslöjar svaret."""
    text = _mask_title(text, row["title"])
    if row["original_title"] and row["original_title"] != row["title"]:
        text = _mask_title(text, row["original_title"])
    text = _mask_title(text, re.sub(r"\s*(Collection|Samlingen|- Samling)$", "", row["collection_name"] or ""))
    names = []
    for c in (db.jl(row["cast_json"]) or [])[:20]:
        for n in (c.get("character") or "", c.get("name") or ""):
            for part in re.split(r"\s*/\s*|\s*\(", n):
                names += re.findall(r"[A-ZÀ-Þ][\wÀ-ÿ'-]+", part)
    for n in db.jl(row["directors"]) or []:
        names += re.findall(r"[A-ZÀ-Þ][\wÀ-ÿ'-]+", n)
    return _mask_words(text, names, False, 3)


_QPOOL = {"t": 0}


def _quiz_pool():
    """Urvalet hålls i minnet (förnyas var 20:e minut) så att varje fråga bara kräver uppslag per id –
    ORDER BY RANDOM() över hela filmtabellen blir långsamt i en stor databas."""
    if time.time() - _QPOOL["t"] < 1200 and _QPOOL.get("all"):
        return _QPOOL
    conn = db.connect()
    quotes.ensure()
    plex = {r[0] for r in conn.execute("SELECT DISTINCT tmdb_id FROM plex_items WHERE tmdb_id IS NOT NULL")}
    qids = {r[0] for r in conn.execute("SELECT DISTINCT movie_id FROM quotes")}
    meta, tag, plot, quote = {}, [], [], []
    for r in conn.execute(f"""SELECT m.id, m.year, m.genres, LENGTH(COALESCE(m.tagline,'')) tl, LENGTH(COALESCE(m.overview,'')) ol
                              FROM movies m WHERE {_quiz_pool_sql()}"""):
        meta[r["id"]] = (r["year"] or 2000, set((db.jl(r["genres"]) or [])[:3]))
        if r["tl"] >= 15:
            tag.append(r["id"])
        if r["ol"] >= 80:
            plot.append(r["id"])
        if r["id"] in qids:
            quote.append(r["id"])
    _QPOOL.update(t=time.time(), all=list(meta), meta=meta, plex=plex, tagline=tag, plot=plot, quote=quote)
    return _QPOOL


def _quiz_draw(ids, plex):
    if not ids:
        return None
    if random.random() < 0.5:
        inp = [i for i in random.sample(ids, min(len(ids), 400)) if i in plex]
        if inp:
            return random.choice(inp)
    return random.choice(ids)


def _quiz_pick(kind):
    pool = _quiz_pool()
    mid = _quiz_draw(pool.get(kind) or [], pool["plex"])
    if not mid:
        return None, None, None
    conn = db.connect()
    r = conn.execute("SELECT * FROM movies WHERE id=?", (mid,)).fetchone()
    if not r:
        return None, None, None
    if kind == "quote":
        q = conn.execute("SELECT text, character FROM quotes WHERE movie_id=? ORDER BY RANDOM() LIMIT 1", (mid,)).fetchone()
        return (r, _mask_names(q["text"], r), q["character"]) if q else (None, None, None)
    if kind == "tagline":
        return r, _mask_names(r["tagline"], r), None
    sents = re.split(r"(?<=[.!?])\s+", r["overview"].strip())
    text = " ".join(sents[:2])
    if len(text) > 280:
        text = text[:277].rsplit(" ", 1)[0] + " …"
    return r, re.sub(r"___(\s+___)+", "___", _mask_names(text, r)), None


def _quiz_choices(row):
    pool = _quiz_pool()
    genres = set((db.jl(row["genres"]) or [])[:3])
    year = row["year"] or 2000
    sample = random.sample(pool["all"], min(len(pool["all"]), 3000))
    good = [i for i in sample if i != row["id"] and abs(pool["meta"][i][0] - year) <= 15 and pool["meta"][i][1] & genres]
    pick = good[:3]
    for i in sample:
        if len(pick) >= 3:
            break
        if i != row["id"] and i not in pick:
            pick.append(i)
    conn = db.connect()
    q = ",".join("?" * len(pick))
    rows = list(conn.execute(f"SELECT id, title, year, poster_path FROM movies WHERE id IN ({q})", pick).fetchall()) if pick else []
    ch = [{"movie_id": r["id"], "title": r["title"], "year": r["year"], "poster_path": r["poster_path"]}
          for r in rows[:3] + [row]]
    random.shuffle(ch)
    return ch


def _b64u(b):
    import base64
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


@route("/api/v1/games/quote-quiz/status", methods=("GET",))
def quote_quiz_status(request):
    quotes.ensure()
    st = quotes.stats()
    n = db.connect().execute(f"SELECT COUNT(*) FROM movies m WHERE {_quiz_pool_sql()} AND LENGTH(COALESCE(m.tagline,'')) >= 15").fetchone()[0]
    return ok({"enabled": n >= 20 or st["movies"] >= 20, "quotes": st["quotes"], "quote_movies": st["movies"]})


def _quiz_question_sync():
    now = time.time()
    for k in [k for k, t in _QUIZ.items() if now - t > 86400]:
        _QUIZ.pop(k, None)
    has_quotes = len(_quiz_pool()["quote"]) >= 20
    kinds = ["quote"] * 6 + ["tagline"] * 3 + ["plot"] * 2 if has_quotes else ["tagline"] * 3 + ["plot"] * 2
    for _ in range(4):
        kind = random.choice(kinds)
        row, text, char = _quiz_pick(kind)
        if row:
            return {"question_token": _quiz_token(row["id"]), "quote_text": text, "character": char, "kind": kind,
                    "label": _QUIZ_LABEL[kind], "choices": _quiz_choices(row)}
    return None


@route("/api/v1/games/quote-quiz/question", methods=("GET",))
async def quote_quiz_question(request):
    # Körs i en egen tråd så att resten av sidan inte väntar medan urvalet byggs
    q = await asyncio.to_thread(_quiz_question_sync)
    return ok(q) if q else err("Inga frågor finns än.", 404)


@route("/api/v1/games/quote-quiz/reveal-pack", methods=("GET",))
def quote_quiz_reveal(request):
    q = _quiz_open(request.query_params.get("question_token") or "")
    if not q:
        return err("Frågan har gått ut.", 410)
    row = _movie_row(q[0])
    detail = movie_detail(row, UserState(uid(request)))
    data = json.dumps(detail, ensure_ascii=False).encode()
    key = q[1]
    enc = bytes(b ^ key[i % len(key)] for i, b in enumerate(data))
    return ok({"encrypted_reveal": "v1." + _b64u(enc)})


@route("/api/v1/games/quote-quiz/answer", methods=("POST",))
def quote_quiz_answer(request):
    b = body_sync(request)
    token = str(b.get("question_token") or "")
    q = _quiz_open(token)
    if not q:
        return err("Frågan har gått ut.", 410)
    try:
        picked = int(b.get("picked_movie_id"))
    except (TypeError, ValueError):
        return err("Ogiltigt svar.", 400)
    correct = picked == q[0]
    first = token not in _QUIZ
    _QUIZ[token] = time.time()
    return ok({"correct": correct, "points_earned": 1 if correct and first else 0,
               "picked_movie_id": picked, "reveal_key": _b64u(q[1])})


@route("/api/v1/games/quote-quiz/best", methods=("GET", "POST"))
def quote_quiz_best(request):
    u = uid(request)
    key = f"quote_quiz_best:{u}"
    best = int(db.get_meta(key, 0) or 0) if u else 0
    if request.method == "POST":
        try:
            score = max(0, min(10, int((body_sync(request)).get("score") or 0)))
        except (TypeError, ValueError):
            score = 0
        improved = bool(u) and score > best
        if improved:
            db.set_meta(key, score)
            best = score
        return ok({"best_score": best, "improved": improved})
    return ok({"best_score": best})


@route("/api/v1/movies/similar/multi", methods=("GET",))
def movie_similar_multi(request):
    """Discover: filmer som passar alla valda filmer (2–3 st). Högst poäng till dem som liknar flera."""
    ids = [int(x) for x in (request.query_params.get("ids") or "").split(",") if x.strip().isdigit()][:5]
    limit = min(int(request.query_params.get("limit") or 8), 40)
    st = UserState(uid(request))
    score, hits, rows = {}, {}, {}
    for mid in ids:
        for r in similar_rows(mid, 80):
            if r["id"] in ids:
                continue
            score[r["id"]] = score.get(r["id"], 0) + float(r["score"] or 0)
            hits[r["id"]] = hits.get(r["id"], 0) + 1
            rows[r["id"]] = r
    best = sorted(score, key=lambda i: (-hits[i], -score[i]))[:limit]
    movies = [dict(movie_card(rows[i], st), similarity=round(score[i], 1), matched_seeds=hits[i]) for i in best]
    return ok({"movies": movies, "results": movies, "items": movies, "total": len(movies)})


@route("/api/v1/movies/{mid:int}/graph-neighbors", methods=("GET",))
def movie_graph_neighbors(request):
    """Discover: filmgrafen – de mest lika filmerna till en film."""
    mid = request.path_params["mid"]
    limit = min(int(request.query_params.get("limit") or 8), 30)
    st = UserState(uid(request))
    row = _movie_row(mid)
    neighbors = [dict(movie_card(r, st), similarity=round(r["score"], 1)) for r in similar_rows(mid, limit)]
    return ok({"center": movie_card(row, st) if row else None, "neighbors": neighbors})


@route("/api/v1/movies/{mid:int}/watch-providers", methods=("GET",))
def movie_providers(request):
    row = _movie_row(request.path_params["mid"])
    if not row:
        return err("Not found", 404)
    region = (request.query_params.get("region") or config.WATCH_REGION).upper()
    prov = db.jl(row["providers"], {}).get(region, {})
    conn = db.connect()
    pinfo = {r["id"]: r for r in conn.execute("SELECT * FROM providers")}

    def expand(ids):
        out = []
        for i in ids or []:
            p = pinfo.get(i)
            if p:
                out.append({"provider_id": i, "provider_name": p["name"], "logo_url": poster_url(p["logo_path"], "w92"),
                            "logo_path": p["logo_path"], "display_priority": p["priority"],
                            "affiliate_url": prov.get("link"), "url": prov.get("link")})
        return out

    data = {"region": region, "link": prov.get("link"), "flatrate": expand(prov.get("flatrate")),
            "free": expand(prov.get("free")), "ads": expand(prov.get("ads")), "rent": expand(prov.get("rent")),
            "buy": expand(prov.get("buy"))}
    rk = UserState().plex.get(row["id"])
    if rk:
        data["plex"] = {"available": True, "url": config.plex_web_url(rk)}
    data["providers"] = data["flatrate"] + data["free"] + data["ads"]
    return ok(data)


@route("/api/v1/movies/{mid:int}/trailer", methods=("GET",))
def movie_trailer(request):
    row = _movie_row(request.path_params["mid"])
    key = row["trailer_key"] if row else None
    return ok({"youtube_key": key or "no_trailer", "trailer_youtube_key": key or "no_trailer"})


@route("/api/v1/movies/{mid:int}/crew-photos", methods=("GET",))
def movie_crew_photos(request):
    from .serializers import crew_photos
    row = _movie_row(request.path_params["mid"])
    return ok(crew_photos(row) if row else {})


@route("/api/v1/movies/{mid:int}/cast", methods=("GET",))
def movie_cast(request):
    row = _movie_row(request.path_params["mid"])
    if not row:
        return ok([])
    return ok(movie_detail(row, UserState())["cast"])


def _unified(q, limit, tmdb_ids=()):
    conn = db.connect()
    like = f"%{q}%"
    out = []
    st = UserState()
    seen = set()
    for r in conn.execute("""SELECT * FROM movies WHERE title LIKE ? OR original_title LIKE ?
            ORDER BY (title LIKE ?) DESC, popularity DESC LIMIT ?""", (like, like, f"{q}%", limit)):
        seen.add(r["id"])
        out.append(dict(movie_card(r, st), type="movie"))
    # Träffar från TMDB som inte matchade på titeln lokalt (annan stavning eller översatt titel)
    extra = [i for i in tmdb_ids if i not in seen][:max(0, limit - len(out))]
    if extra:
        rows = {r["id"]: r for r in conn.execute(
            "SELECT * FROM movies WHERE id IN (%s)" % ",".join("?" * len(extra)), extra)}
        for i in extra:
            if i in rows:
                out.append(dict(movie_card(rows[i], st), type="movie"))
    for r in conn.execute("""SELECT p.id, p.name, p.profile_path, mp.role, COUNT(*) movie_count
            FROM people p JOIN movie_people mp ON mp.person_id=p.id WHERE p.name LIKE ?
            GROUP BY p.id, mp.role ORDER BY movie_count DESC LIMIT ?""", (like, max(5, limit // 3))):
        out.append(dict(person(r, r["role"]), type=r["role"]))
    for r in conn.execute("""SELECT l.*, (SELECT COUNT(*) FROM list_movies WHERE list_id=l.id) movie_count
            FROM lists l WHERE l.name LIKE ? ORDER BY popularity DESC LIMIT 5""", (like,)):
        out.append(dict(list_summary(r), type="list"))
    return out


def _local_title_hits(q):
    like = f"%{q}%"
    return db.connect().execute("SELECT COUNT(*) FROM (SELECT 1 FROM movies WHERE title LIKE ? OR original_title LIKE ? LIMIT 3)",
                                (like, like)).fetchone()[0]


@route("/api/v1/movies/search-unified/", methods=("GET",))
@route("/api/v1/movies/unified-autocomplete/", methods=("GET",))
@route("/api/v1/movies/autocomplete/", methods=("GET",))
async def movies_unified(request):
    """Sök: först i den lokala databasen, sedan i TMDB. Det som bara finns i TMDB hämtas in och visas direkt.
    Sökresultatsidan frågar alltid TMDB; rullistan medan man skriver bara när lokalt ger färre än 3 titlar."""
    q = (request.query_params.get("q") or "").strip()
    if len(q) < 2:
        return ok([])
    try:
        limit = max(1, min(50, int(request.query_params.get("limit") or 20)))
    except ValueError:
        limit = 20
    full = request.url.path.startswith("/api/v1/movies/search-unified")
    tmdb_ids = []
    if tmdb_import.configured() and (full or (len(q) >= 3 and await bg.run_db(_local_title_hits, q) < 3)) \
            and not rate_limited(request, "tmdb-search", 40, 60):
        try:
            tmdb_ids = await asyncio.wait_for(asyncio.shield(bg.run_isolated(tmdb_import.search_ids, q, 10 if full else 5)),
                                              timeout=8 if full else 5)
        except asyncio.TimeoutError:
            log.info("TMDB-sökning för %r tog för lång tid – träffarna kommer med nästa sökning", q)
        except Exception as ex:  # noqa: BLE001
            log.info("TMDB-sökning för %r misslyckades: %s", q, ex)
    return ok(await bg.run_db(_unified, q, limit, tmdb_ids or ()))


@route("/api/v1/movies/search/", methods=("GET",))
@route("/api/v1/movies/search", methods=("GET",))
def movies_title_search(request):
    p = merged_params(request)
    return ok(search(p, uid(request)))


@route("/api/v1/movies/random", methods=("GET",))
@route("/api/v1/movies/random/", methods=("GET",))
def movies_random(request):
    """Slumpad film (eller serie med media=tv). Följer inställningarna i Random movie: betyg, år, genrer, uteslutna."""
    q = request.query_params
    media = "tv" if q.get("media") == "tv" else "movie"
    try:
        limit = max(1, min(20, int(q.get("limit") or 1)))
    except ValueError:
        limit = 1
    where = ["COALESCE(media_type,'movie')=?", "vote_count >= ?", "poster_path IS NOT NULL"]
    args = [media, 150 if media == "tv" else 300]

    def num(name):
        try:
            return float(q.get(name)) if q.get(name) not in (None, "") else None
        except ValueError:
            return None
    if num("min_rating") is not None:
        where.append("vote_average >= ?"); args.append(num("min_rating"))
    if num("max_rating") is not None and num("max_rating") < 10:
        where.append("vote_average <= ?"); args.append(num("max_rating"))
    if num("year_min") is not None:
        where.append("year >= ?"); args.append(int(num("year_min")))
    if num("year_max") is not None:
        where.append("year <= ?"); args.append(int(num("year_max")))
    genres = [g.strip() for g in (q.get("genres") or "").split(",") if g.strip()]
    if genres:
        where.append("(" + " OR ".join("genres LIKE ?" for _ in genres) + ")")
        args += [f'%"{g}"%' for g in genres]
    for g in [g.strip() for g in (q.get("exclude_genres") or "").split(",") if g.strip()]:
        where.append("genres NOT LIKE ?"); args.append(f'%"{g}"%')
    ex = [int(x) for x in (q.get("exclude_ids") or "").split(",") if x.strip().isdigit()][:500]
    if ex:
        where.append("id NOT IN (%s)" % ",".join("?" * len(ex))); args += ex
    conn = db.connect()
    sql = f"SELECT * FROM movies WHERE {' AND '.join(where)} ORDER BY RANDOM() LIMIT ?"
    rows = conn.execute(sql, args + [limit]).fetchall()
    if not rows and (genres or ex):        # för snäva filter: släpp genrerna, behåll typen
        rows = conn.execute("SELECT * FROM movies WHERE COALESCE(media_type,'movie')=? AND vote_count >= 100 "
                            "ORDER BY RANDOM() LIMIT ?", (media, limit)).fetchall()
    st = UserState(uid(request))
    return ok([movie_card(r, st) for r in rows])


@route("/api/v1/trending/widget-movies", methods=("GET",))
def trending(request):
    rows = db.connect().execute("SELECT * FROM movies WHERE year >= strftime('%Y','now') - 1 "
                                "ORDER BY popularity DESC LIMIT 20").fetchall()
    st = UserState(uid(request))
    movies = [movie_card(r, st) for r in rows]
    return ok({"movies": movies, "items": movies})


# ------------------------------------------------------------------ dilemma solver

@route("/api/v1/dilemma/finalists", methods=("GET",))
async def dilemma_finalists(request):
    scope = dilemma.scope_from_request(request)
    try:
        return ok(await dilemma.finalists_media(dict(request.query_params), uid(request), scope,
                                                dilemma.media_from_request(request, tv_mode(request))))
    except Exception as ex:  # noqa: BLE001
        log.warning("Förslag (%s) misslyckades: %s", scope, ex)
        return ok(dilemma.finalists(dict(request.query_params), uid(request), "all",
                                    "tv" if tv_mode(request) else "movie"))


@route("/api/v1/dilemma/sources", methods=("GET",))
def dilemma_sources(request):
    u = current_user(request)
    if not u:
        return ok({"sources": []})
    conn = db.connect()
    sources = []
    if conn.execute("SELECT 1 FROM watchlist WHERE user_id=? LIMIT 1", (u["id"],)).fetchone():
        sources.append("watchlist")
    if conn.execute("SELECT 1 FROM ratings WHERE user_id=? AND rating >= 8 LIMIT 1", (u["id"],)).fetchone():
        sources.append("rewatch")
    return ok({"sources": sources})


# ------------------------------------------------------------------ listor

def _list_previews(list_ids):
    conn = db.connect()
    out = {}
    for lid in list_ids:
        rows = conn.execute("""SELECT m.id, m.title, m.poster_path FROM list_movies lm JOIN movies m ON m.id=lm.movie_id
            WHERE lm.list_id=? AND m.poster_path IS NOT NULL ORDER BY lm.rank LIMIT 4""", (lid,)).fetchall()
        out[lid] = [{"id": r["id"], "movie_id": r["id"], "name": r["title"], "poster_url": poster_url(r["poster_path"], "w342")}
                    for r in rows]
    return out


def _lists_query(where="", args=(), order="l.popularity DESC", limit=30, offset=0):
    conn = db.connect()
    rows = conn.execute(f"""SELECT l.*, (SELECT COUNT(*) FROM list_movies WHERE list_id=l.id) movie_count
        FROM lists l {where} ORDER BY {order} LIMIT ? OFFSET ?""", (*args, limit, offset)).fetchall()
    prev = _list_previews([r["id"] for r in rows])
    return [list_summary(r, prev[r["id"]]) for r in rows]


@route("/api/v1/lists/", methods=("GET",))
@route("/api/v1/lists", methods=("GET",))
@route("/api/v1/lists/search/", methods=("GET",))
def lists_index(request):
    qp = request.query_params
    page = int(qp.get("page") or 1)
    size = min(100, int(qp.get("page_size") or qp.get("limit") or 30))
    where, args = "", []
    q = (qp.get("q") or qp.get("search") or "").strip()
    if q:
        where, args = "WHERE l.name LIKE ?", [f"%{q}%"]
    sort = qp.get("sort_by") or "popularity"
    order = {"name": "l.name COLLATE NOCASE", "movie_count": "movie_count", "popularity": "l.popularity",
             "random": "RANDOM()"}.get(sort, "l.popularity")
    order += " ASC" if (qp.get("sort_order") == "asc" or (sort == "name" and not qp.get("sort_order"))) else " DESC"
    total = db.connect().execute(f"SELECT COUNT(*) FROM lists l {where}", args).fetchone()[0]
    lists = _lists_query(where, args, order, size, (page - 1) * size)
    return ok({"lists": lists, "items": lists, "total": total, "page": page, "page_size": size,
               "total_pages": max(1, -(-total // size))})


@route("/api/v1/lists/random/", methods=("GET",))
@route("/api/v1/lists/random", methods=("GET",))
def lists_random(request):
    qp = request.query_params
    limit = min(50, int(qp.get("limit") or 10))
    excl = [int(x) for x in (qp.get("exclude_ids") or "").split(",") if x.strip().isdigit()]
    where = "WHERE l.kind != 'collection'"
    if excl:
        where += " AND l.id NOT IN (%s)" % ",".join(map(str, excl))
    return ok(_lists_query(where, (), "RANDOM()", limit))


@route("/api/v1/lists/by-movie-id/{mid:int}", methods=("GET",))
def lists_by_movie(request):
    mid = request.path_params["mid"]
    me = uid(request)
    own = []
    if me:   # egna listor och listor andra delat som har titeln visas först
        for (lid,) in db.connect().execute("""SELECT l.id FROM user_lists l JOIN user_list_movies ul ON ul.list_id=l.id
                WHERE ul.movie_id=? AND (l.user_id=? OR l.shared=1) ORDER BY l.user_id != ?, l.updated_at DESC LIMIT 10""",
                                           (mid, me, me)):
            d = userlists.api_list(userlists.BASE + lid, me)
            if d:
                own.append(d)
    return ok(own + _lists_query("WHERE l.id IN (SELECT list_id FROM list_movies WHERE movie_id=?)", (mid,),
                                 "l.popularity DESC", 30))


# ------------------------------------------------------------------ collections (startsidan)

@route("/api/local/collections", methods=("GET",))
def collections_get(request):
    cfg = curated.config()
    u = current_user(request)
    admin = bool(u and u["is_admin"])
    return ok({"enabled": cfg.get("enabled", True), "is_admin": admin,
               "items": curated.items(include_disabled=admin),
               "random": curated.random_settings() if admin else None})


def _coll_admin(request):
    return _alerts_admin(request)


@route("/api/local/admin/collections", methods=("POST", "PUT"))
def collections_admin(request):
    u, e = _coll_admin(request)
    if e:
        return e
    body = body_sync(request)
    if request.method == "PUT":          # hela raden av/på och ordningen
        if "enabled" in body:
            curated.set_section(body["enabled"])
        if isinstance(body.get("order"), list):
            curated.reorder([str(k) for k in body["order"]])
        if isinstance(body.get("random"), dict):
            rr = body["random"]
            try:
                curated.set_random(rr.get("enabled"), rr.get("count"))
            except (TypeError, ValueError):
                return err("Ogiltigt antal.", 400)
            curated.rotate_bg()
        elif body.get("reshuffle"):
            curated.rotate_bg()
        return ok({"enabled": curated.config().get("enabled", True), "items": curated.items(True),
                   "random": curated.random_settings()})
    try:
        key = curated.add(body.get("title"), body.get("url"), body.get("note"))
    except ValueError as ex:
        return err(str(ex), 400)
    curated.build_bg([key])
    return ok({"key": key, "items": curated.items(True)})


@route("/api/local/admin/collections/{key}", methods=("PUT", "DELETE"))
def collections_admin_one(request):
    u, e = _coll_admin(request)
    if e:
        return e
    key = request.path_params["key"]
    if request.method == "DELETE":
        if not curated.remove(key):
            return err("Finns inte.", 404)
    else:
        body = body_sync(request)
        if body.get("rebuild"):
            curated.build_bg([key])
        elif not curated.update(key, **{k: body[k] for k in ("enabled", "title", "note") if k in body}):
            return err("Finns inte.", 404)
    return ok({"enabled": curated.config().get("enabled", True), "items": curated.items(True)})


@route("/api/v1/user-lists/{lid:int}", methods=("GET",))
@route("/api/v1/lists/{lid:int}", methods=("GET",))
def list_get(request):
    lid = request.path_params["lid"]
    conn = db.connect()
    if userlists.is_user_list(lid):          # egen lista (Mina listor)
        d = userlists.api_list(lid, uid(request))
        if not d:
            return err("The requested resource was not found.", 404)
        rows = conn.execute("""SELECT m.*, lm.rank FROM user_list_movies lm JOIN movies m ON m.id=lm.movie_id
            WHERE lm.list_id=? ORDER BY lm.rank""", (lid - userlists.BASE,)).fetchall()
        st = UserState(uid(request))
        movies = [dict(movie_card(r, st), rank=r["rank"], list_order=r["rank"]) for r in rows]
        d.update({"movies": movies, "items": movies})
        return ok(d)
    row = conn.execute("SELECT l.*, (SELECT COUNT(*) FROM list_movies WHERE list_id=l.id) movie_count FROM lists l "
                       "WHERE id=?", (lid,)).fetchone()
    if not row:
        return err("The requested resource was not found.", 404)
    qp = request.query_params
    rows = conn.execute("""SELECT m.*, lm.rank FROM list_movies lm JOIN movies m ON m.id=lm.movie_id
        WHERE lm.list_id=? ORDER BY lm.rank""", (lid,)).fetchall()
    max_rank = qp.get("max_rank")
    if max_rank and max_rank.isdigit():
        rows = [r for r in rows if r["rank"] <= int(max_rank)]
    sample = qp.get("sample")
    if sample and sample.isdigit():
        rnd = random.Random(qp.get("seed") or 0)
        rows = rnd.sample(rows, min(int(sample), len(rows)))
    st = UserState(uid(request))
    movies = [dict(movie_card(r, st), rank=r["rank"], list_order=r["rank"]) for r in rows]
    d = list_summary(row, _list_previews([lid])[lid])
    d.update({"movies": movies, "items": movies})
    return ok(d)


@route("/api/v1/lists/{lid:int}/similar", methods=("GET",))
def list_similar(request):
    lid = request.path_params["lid"]
    return ok(_lists_query("""WHERE l.id != ? AND l.id IN (SELECT lm2.list_id FROM list_movies lm1
        JOIN list_movies lm2 ON lm2.movie_id=lm1.movie_id WHERE lm1.list_id=? GROUP BY lm2.list_id
        ORDER BY COUNT(*) DESC LIMIT 12)""", (lid, lid), "l.popularity DESC", 12))


@route("/api/v1/utils/curated-list-ids", methods=("GET",))
def curated_ids(request):
    return ok({"tspdt_list_id": awards.TSPDT, "sight_and_sound_list_id": awards.SS, "a24_list_id": awards.A24,
               "criterion_list_id": awards.CRITERION, "book_adaptations_list_id": awards.BOOKS,
               "oscars_best_picture_list_id": awards.OSCARS_BP, "founder_picks_list_id": None})


@route("/api/v1/awards/events", methods=("GET",))
async def awards_events(request):
    wr = (request.query_params.get("with_results_only") or "true").lower() != "false"
    return ok(await asyncio.to_thread(awards.events, wr))


@route("/api/v1/awards/categories", methods=("GET",))
async def awards_categories(request):
    qp = request.query_params
    wr = (qp.get("with_results_only") or "true").lower() != "false"
    return ok(await asyncio.to_thread(awards.categories, qp.get("event_slug"), wr))


# ------------------------------------------------------------------ personer

def _person_movies(role, name, request):
    conn = db.connect()
    p = conn.execute("SELECT * FROM people WHERE name=? COLLATE NOCASE ORDER BY "
                     "(SELECT COUNT(*) FROM movie_people WHERE person_id=people.id) DESC LIMIT 1", (name,)).fetchone()
    if not p:
        return ok([])
    rows = conn.execute("""SELECT m.*, mp.character FROM movie_people mp JOIN movies m ON m.id=mp.movie_id
        WHERE mp.person_id=? AND mp.role=? ORDER BY m.release_date DESC""", (p["id"], role)).fetchall()
    st = UserState(uid(request))
    # Frontenden förväntar sig en ren lista med filmer
    return ok([dict(movie_card(r, st), character_name=r["character"]) for r in rows])


for _role, _seg in (("actor", "actors"), ("director", "directors"), ("writer", "writers"),
                    ("composer", "composers"), ("cinematographer", "cinematographers")):
    def _mk(role):
        async def handler(request):
            return _person_movies(role, request.path_params["name"], request)
        return handler
    ROUTES.append(Route(f"/api/v1/{_seg}/{{name}}/movies", _mk(_role), methods=["GET"]))


@route("/api/v1/actors/{name}", methods=("GET",))
def actor_get(request):
    name = request.path_params["name"]
    if name in ("random", "search", "crush-names", "cinematic-crushes"):
        return ok([])
    p = db.connect().execute("SELECT * FROM people WHERE name=? COLLATE NOCASE", (name,)).fetchone()
    return ok(person(p, "actor")) if p else err("Not found", 404)


def _people_list(role, limit, order="movie_count DESC"):
    rows = db.connect().execute(f"""SELECT p.id, p.name, p.profile_path, COUNT(*) movie_count FROM movie_people mp
        JOIN people p ON p.id=mp.person_id WHERE mp.role=? GROUP BY p.id ORDER BY {order} LIMIT ?""",
                                (role, limit)).fetchall()
    return [person(r, role) for r in rows]


@route("/api/v1/actors/random/", methods=("GET",))
def actors_random(request):
    return ok(_people_list("actor", int(request.query_params.get("limit") or 10), "RANDOM()"))


@route("/api/v1/directors/", methods=("GET",))
@route("/api/v1/directors/most-listed", methods=("GET",))
def directors_list(request):
    return ok(_people_list("director", int(request.query_params.get("limit") or 30)))


@route("/api/v1/actors/", methods=("GET",))
def actors_list(request):
    qp = request.query_params
    size = int(qp.get("page_size") or qp.get("limit") or 60)
    items = _people_list("actor", size)
    return ok({"actors": items, "items": items, "total": len(items)})


# ------------------------------------------------------------------ referensdata

@route("/api/v1/genres-themes/master-genres", methods=("GET",))
def master_genres(request):
    gs = set()
    media = "tv" if tv_mode(request) else "movie"
    for (g,) in db.connect().execute("SELECT genres FROM movies WHERE COALESCE(media_type,'movie')=?", (media,)):
        gs.update(db.jl(g))
    return ok(sorted(gs))


_provider_cache = {}


@route("/api/v1/utils/watch-providers", methods=("GET",))
def watch_providers(request):
    region = (request.query_params.get("region") or config.WATCH_REGION).upper()
    conn = db.connect()
    key = (region, conn.execute("SELECT COUNT(*), MAX(updated_at) FROM movies").fetchone()[:])
    if key in _provider_cache:
        return ok(_provider_cache[key])
    counts = {}
    for (p,) in conn.execute("SELECT providers FROM movies"):
        for i in db.jl(p, {}).get(region, {}).get("flatrate", []):
            counts[i] = counts.get(i, 0) + 1
    rows = conn.execute("SELECT * FROM providers").fetchall()
    out = [{"provider_id": r["id"], "id": r["id"], "provider_name": r["name"], "name": r["name"],
            "logo_url": poster_url(r["logo_path"], "w92"), "logo_path": r["logo_path"],
            "display_priority": r["priority"], "movie_count": counts.get(r["id"], 0)}
           for r in rows if counts.get(r["id"])]
    out.sort(key=lambda x: -x["movie_count"])
    _provider_cache.clear()
    _provider_cache[key] = out
    return ok(out)


@route("/api/v1/utils/watch-provider-regions", methods=("GET",))
def provider_regions(request):
    regions = set()
    for (p,) in db.connect().execute("SELECT providers FROM movies LIMIT 2000"):
        regions.update(db.jl(p, {}).keys())
    return ok([{"iso_3166_1": r, "code": r, "english_name": r, "name": r} for r in sorted(regions)])


@route("/api/v1/feature-flags", methods=("GET",))
def feature_flags(request):
    from .search import feature_flags as _ff
    # Genreträd, temagrupper och språkgrupper som i filmdilemma.com
    return ok(_ff())


@route("/api/v1/app/config", methods=("GET",))
def app_config(request):
    return ok({})


# ------------------------------------------------------------------ användarens data

@route("/api/v1/me/watched/{mid:int}", methods=("POST", "PUT"))
def watched_add(request):
    u, e = require_user(request)
    if e:
        return e
    conn = db.connect()
    conn.execute("INSERT OR IGNORE INTO watched(user_id,movie_id) VALUES(?,?)", (u["id"], request.path_params["mid"]))
    conn.commit()
    return ok({"watched": True})


@route("/api/v1/me/watched/{mid:int}", methods=("DELETE",))
def watched_del(request):
    u, e = require_user(request)
    if e:
        return e
    conn = db.connect()
    conn.execute("DELETE FROM watched WHERE user_id=? AND movie_id=?", (u["id"], request.path_params["mid"]))
    conn.commit()
    return ok({"watched": False})


@route("/api/v1/me/ratings", methods=("PUT", "POST"))
def rating_set(request):
    u, e = require_user(request)
    if e:
        return e
    b = body_sync(request)
    mid = int(b.get("movie_id") or 0)
    rating = b.get("rating")
    if not mid or rating is None:
        return err("movie_id och rating krävs")
    conn = db.connect()
    conn.execute("INSERT INTO ratings(user_id,movie_id,rating) VALUES(?,?,?) "
                 "ON CONFLICT(user_id,movie_id) DO UPDATE SET rating=excluded.rating", (u["id"], mid, float(rating)))
    conn.execute("INSERT OR IGNORE INTO watched(user_id,movie_id) VALUES(?,?)", (u["id"], mid))
    conn.commit()
    return ok({"movie_id": mid, "rating": float(rating)})


@route("/api/v1/me/ratings", methods=("GET",))
def ratings_get(request):
    u = current_user(request)
    if not u:
        return ok([])
    conn = db.connect()
    mid = request.query_params.get("movie_id")
    if mid:
        r = conn.execute("SELECT rating FROM ratings WHERE user_id=? AND movie_id=?", (u["id"], int(mid))).fetchone()
        return ok({"movie_id": int(mid), "rating": r["rating"] if r else None})
    rows = conn.execute("""SELECT m.*, r.rating my_r FROM ratings r JOIN movies m ON m.id=r.movie_id
        WHERE r.user_id=? ORDER BY r.created_at DESC""", (u["id"],)).fetchall()
    st = UserState(u["id"])
    movies = [movie_card(r, st) for r in rows]
    return ok({"movies": movies, "items": movies, "ratings": movies, "total": len(movies)})


@route("/api/v1/me/ratings/{mid:int}", methods=("DELETE",))
def rating_del(request):
    u, e = require_user(request)
    if e:
        return e
    conn = db.connect()
    conn.execute("DELETE FROM ratings WHERE user_id=? AND movie_id=?", (u["id"], request.path_params["mid"]))
    conn.commit()
    return ok()


def _ids_param(request):
    ids = []
    for v in request.query_params.getlist("movie_ids"):
        ids += [int(x) for x in v.split(",") if x.strip().isdigit()]
    return ids[:500]


@route("/api/v1/me/watched/map", methods=("GET",))
def watched_map(request):
    u = current_user(request)
    ids = _ids_param(request)
    if not u or not ids:
        return ok({"watched": {}, "available": bool(u)})
    rows = db.connect().execute("""SELECT w.movie_id, w.source, w.watched_at,
        EXISTS(SELECT 1 FROM ratings r WHERE r.user_id=w.user_id AND r.movie_id=w.movie_id) rated
        FROM watched w WHERE w.user_id=? AND w.movie_id IN (%s)""" % ",".join("?" * len(ids)),
                                (u["id"], *ids)).fetchall()
    return ok({"watched": {str(r["movie_id"]): {"watched": True, "locked": bool(r["rated"]), "source": r["source"],
                                                "watched_at": r["watched_at"]} for r in rows},
               "available": True})


@route("/api/v1/me/ratings/map", methods=("GET",))
def ratings_map(request):
    u = current_user(request)
    ids = _ids_param(request)
    if not u or not ids:
        return ok({"ratings": {}})
    rows = db.connect().execute("SELECT movie_id, rating FROM ratings WHERE user_id=? AND movie_id IN (%s)"
                                % ",".join("?" * len(ids)), (u["id"], *ids)).fetchall()
    return ok({"ratings": {str(r["movie_id"]): r["rating"] for r in rows}})


@route("/api/v1/me/rated-movies", methods=("GET",))
def rated_movies(request):
    u, e = require_user(request)
    if e:
        return e
    rows = db.connect().execute("""SELECT m.*, r.rating my_r, r.created_at rated_at FROM ratings r
        JOIN movies m ON m.id=r.movie_id WHERE r.user_id=? ORDER BY r.created_at DESC""", (u["id"],)).fetchall()
    st = UserState(u["id"])
    movies = [dict(movie_card(r, st), rated_at=r["rated_at"]) for r in rows]
    return ok({"movies": movies, "items": movies, "total": len(movies), "total_pages": 1, "page": 1})


def _user_movies(table, user_id, order_col):
    rows = db.connect().execute(f"""SELECT m.* FROM {table} t JOIN movies m ON m.id=t.movie_id
        WHERE t.user_id=? ORDER BY t.{order_col} DESC""", (user_id,)).fetchall()
    st = UserState(user_id)
    movies = [movie_card(r, st) for r in rows]
    return {"movies": movies, "items": movies, "total": len(movies), "movie_count": len(movies)}


@route("/api/v1/user-lists/me/watchlist/movies", methods=("POST",))
def watchlist_add(request):
    u, e = require_user(request)
    if e:
        return e
    b = body_sync(request)
    mid = int(b.get("movie_id") or 0)
    conn = db.connect()
    conn.execute("INSERT OR IGNORE INTO watchlist(user_id,movie_id) VALUES(?,?)", (u["id"], mid))
    conn.commit()
    return ok({"in_watchlist": True, "movie_id": mid})


@route("/api/v1/user-lists/me/watchlist/movies/{mid:int}", methods=("DELETE",))
def watchlist_del(request):
    u, e = require_user(request)
    if e:
        return e
    conn = db.connect()
    conn.execute("DELETE FROM watchlist WHERE user_id=? AND movie_id=?", (u["id"], request.path_params["mid"]))
    conn.commit()
    return ok({"in_watchlist": False})


@route("/api/v1/user-lists/me/watchlist", methods=("GET",))
@route("/api/v1/user-lists/me/watchlist/", methods=("GET",))
@route("/api/v1/me/watchlist", methods=("GET",))
def watchlist_get(request):
    u, e = require_user(request)
    if e:
        return e
    d = _user_movies("watchlist", u["id"], "added_at")
    d.update({"id": "watchlist", "name": "Watchlist"})
    return ok(d)


@route("/api/v1/me/watched", methods=("GET",))
@route("/api/v1/me/watched/", methods=("GET",))
def watched_get(request):
    u, e = require_user(request)
    if e:
        return e
    return ok(_user_movies("watched", u["id"], "watched_at"))


# ------------------------------------------------------------------ Plex-status och önskningar

_COUNTS = {"at": 0.0, "v": None}


def _config_counts():
    """COUNT(*) över hela filmtabellen vid varje sidvisning är onödigt – räkna om högst en gång i minuten."""
    now = time.monotonic()
    if _COUNTS["v"] is None or now - _COUNTS["at"] > 60:
        c = db.connect()
        _COUNTS["v"] = {"movie_count": c.execute("SELECT COUNT(*) FROM movies").fetchone()[0],
                        "plex_library_count": c.execute("SELECT COUNT(*) FROM plex_library").fetchone()[0]}
        _COUNTS["at"] = now
    return _COUNTS["v"]


@route("/api/local/config", methods=("GET",))
def local_config(request):
    u = current_user(request)
    return ok({
        "plex_configured": plex.configured(),
        "request_backend": config.request_backend(),
        "request_mode": config.request_mode(),
        "require_login": config.REQUIRE_LOGIN,
        "user": auth.user_json(u) if u else None,
        "admin_here": bool(u and u["is_admin"] and admin_here(request)),
        "can_update": bool(u and selfupdate.allowed(u)),
        "import_status": db.get_meta("import_status"),
        "import_progress": db.get_meta("import_progress"),
        **_config_counts(),
        "tvdb": tvdb.configured(),
        "mobile_theme": _mobile_theme(),
        "news_prompted": bool(u and "news_prompted" in u.keys() and u["news_prompted"]),
    })


async def _backfill_external_ids(mid):
    """Serier som importerades innan TheTVDB-id sparades: hämta IMDb- och TVDB-id en gång (0 = saknas)."""
    t = tmdb_import.Tmdb()
    try:
        d = await t.get(f"/tv/{mid - db.TV_OFFSET}/external_ids")
    finally:
        await t.close()
    if not d:
        return None
    conn = db.connect()
    conn.execute("UPDATE movies SET tvdb_id=?, imdb_id=COALESCE(imdb_id, ?) WHERE id=?",
                 (d.get("tvdb_id") or 0, d.get("imdb_id"), mid))
    conn.commit()
    return conn.execute("SELECT media_type, imdb_id, tvdb_id FROM movies WHERE id=?", (mid,)).fetchone()


def external_links(mid, mrow):
    """Länkar till TMDB, IMDb (med betyg från IMDb:s datafiler) och TheTVDB för serier."""
    tv = mid > db.TV_OFFSET
    links = [{"site": "tmdb", "label": "TMDB",
              "url": f"https://www.themoviedb.org/{'tv' if tv else 'movie'}/{mid - db.TV_OFFSET if tv else mid}"}]
    tt = mrow["imdb_id"] if mrow else None
    if tt:
        i = imdb.info(tt)
        links.append({"site": "imdb", "label": "IMDb", "url": f"https://www.imdb.com/title/{tt}/",
                      "rating": i["rating"] if i else None, "votes": i["votes"] if i else None})
    tvdb = mrow["tvdb_id"] if mrow else None
    if tv and not tvdb:
        p = db.connect().execute("SELECT tvdb_id FROM plex_items WHERE tmdb_id=? AND tvdb_id IS NOT NULL LIMIT 1",
                                 (mid,)).fetchone()
        tvdb = p[0] if p else None
    if tv and tvdb:
        links.append({"site": "tvdb", "label": "TheTVDB", "url": f"https://www.thetvdb.com/dereferrer/series/{tvdb}"})
    return links


@route("/api/local/movies/{mid:int}/status", methods=("GET",))
async def local_movie_status(request):
    mid = request.path_params["mid"]
    u = current_user(request)
    st = UserState(u["id"] if u else None)
    rk = st.plex.get(mid)
    conn = db.connect()
    req = conn.execute("SELECT status, detail FROM requests WHERE movie_id=? ORDER BY "
                       "(user_id=?) DESC, created_at DESC LIMIT 1", (mid, u["id"] if u else 0)).fetchone()
    mrow = conn.execute("SELECT media_type, imdb_id, tvdb_id FROM movies WHERE id=?", (mid,)).fetchone()
    if mrow and mid > db.TV_OFFSET and mrow["tvdb_id"] is None and tmdb_import.configured():
        mrow = await _backfill_external_ids(mid) or mrow
    return ok({
        "links": external_links(mid, mrow),
        "plex_rating_key": rk,
        "movie_id": mid,
        "media_type": (mrow["media_type"] if mrow else None) or ("tv" if mid > db.TV_OFFSET else "movie"),
        "on_plex": rk is not None,
        "plex_url": config.plex_web_url(rk) if rk and not accounts.is_local(u) else None,
        "can_request": bool(u) and accounts.can_request(u, (mrow["media_type"] if mrow else None) or
                                                         ("tv" if mid > db.TV_OFFSET else "movie"))
        and (not accounts.is_local(u) or arr.configured(arr.kind_for((mrow["media_type"] if mrow else None) or
                                                                    ("tv" if mid > db.TV_OFFSET else "movie")))),
        "request_quota": accounts.quota(u) if u and not u["is_admin"] else None,
        "request_via": None,      # tjänsterna bakom visas inte för användarna
        "watched": mid in st.watched,
        "request_status": req["status"] if req else None,
        "request_backend": config.request_backend(),
        "request_mode": config.request_mode(),
        "request_detail": public_detail(req["status"], req["detail"]) if req else None,
        "wanted": wanted.summary(u, mid) if u else None,
        "logged_in": bool(u),
        "is_admin": bool(u and u["is_admin"]),
        "plex_configured": plex.configured(),
        "collection": explore.movie_collection(mid) if mid < db.TV_OFFSET else None,
    })


_SERVICES = re.compile(r"seerr|overseerr|jellyseerr|radarr|sonarr|qbittorrent|prowlarr|jackett", re.I)


def public_detail(status, detail):
    """Text om en önskan som visas för användare: aldrig namn på tjänsterna bakom (de loggas i stället)."""
    if not detail or not _SERVICES.search(str(detail)):
        return detail
    low = str(detail).lower()
    if "quota" in low:
        return "Gränsen för antal önskningar är nådd just nu. Be administratören."
    if "blockerad i seerr" in low:
        return "Den här titeln kan inte önskas. Be administratören."
    if "seerr-användaren" in low:     # den gemensamma användaren saknas eller saknar behörighet
        if "saknar rätt" in low:
            return "Det går inte att önska den här typen av titel just nu. Be administratören."
        return "Önskningar är inte färdiginställda än. Be administratören."
    if "finns inte i" in low and "konto" in low:
        return "Ditt konto är inte kopplat till önskningar än. Be administratören."
    if "saknar rätt" in low:
        return "Ditt konto får inte önska den här typen av titel. Be administratören."
    if "redan" in low:
        return "Redan önskad"
    return {"pending": "Väntar på godkännande", "approved": "Godkänd – söker", "sent": "Godkänd – söker",
            "declined": "Nekad", "available": "Klar", "completed": "Klar",
            "failed": "Önskan kunde inte skickas just nu. Försök igen om en stund."}.get(status, "Önskad")


@route("/api/local/requests", methods=("POST",))
async def local_request_create(request):
    u, e = require_user(request)
    if e:
        return e
    b = await body_json(request)
    return await do_request(u, int(b.get("movie_id") or 0))


async def do_request(u, mid):
    """Önskar en titel i användarens eget namn (används av Önska-knappen och av automatisk önskan i kalendern)."""
    row = _movie_row(mid)
    if not row:
        return err("Filmen finns inte.", 404)
    conn = db.connect()
    if conn.execute("SELECT 1 FROM plex_library WHERE tmdb_id=?", (mid,)).fetchone():
        return err("Filmen finns redan i Plex.", 409)
    if accounts.is_local(u):
        return await _local_arr_request(u, row)
    if not u["is_admin"]:
        # Plex-konton: egna behörigheter på sidan om sådana finns. Gränsen gäller alla (även de som önskar
        # via den gemensamma Seerr-användaren, där Seerrs egen gräns inte kan skilja på personerna)
        media = row["media_type"] or "movie"
        if not accounts.can_request(u, media):
            return err(f"Ditt konto får inte önska {'serier' if media == 'tv' else 'filmer'} här. Be administratören.", 403)
        q = accounts.quota(u)
        prev = conn.execute("SELECT status FROM requests WHERE user_id=? AND movie_id=?", (u["id"], mid)).fetchone()
        if q["limit"] and q["left"] == 0 and not (prev and prev["status"] != "failed"):
            when = time.strftime("%-d/%-m kl. %H:%M", time.localtime(q["next_free"])) if q["next_free"] else "om några dagar"
            return err(f"Du har använt dina {q['limit']} önskningar för veckan. Nästa blir ledig {when}.", 429)
    try:
        if config.request_mode() == "watchlist":
            status, detail = await plex.add_to_watchlist(u, row)
            seerr_id = None
        else:
            status, detail, seerr_id = await plex.send_request(row, u)
    except Exception as ex:  # noqa: BLE001
        log.warning("Request misslyckades: %s", ex)
        status, detail, seerr_id = "failed", f"Kunde inte skicka önskan: {ex}", None
    conn.execute("""INSERT INTO requests(user_id,movie_id,status,detail,media_type,seerr_id,updated_at)
        VALUES(?,?,?,?,?,?,CURRENT_TIMESTAMP)
        ON CONFLICT(user_id,movie_id) DO UPDATE SET status=excluded.status, detail=excluded.detail,
        seerr_id=excluded.seerr_id, updated_at=CURRENT_TIMESTAMP""",
                 (u["id"], mid, status, detail, row["media_type"] or "movie", seerr_id))
    requests_view.invalidate()
    conn.commit()
    return ok({"status": status, "detail": detail if u["is_admin"] else public_detail(status, detail)}, 200 if status != "failed" else 502)


async def _local_arr_request(u, row):
    """E-postkonto: önskan går direkt till Radarr (film) eller Sonarr (serie), med rättigheter och veckogräns."""
    media = row["media_type"] or "movie"
    what = "serier" if media == "tv" else "filmer"
    if not accounts.can_request(u, media):
        return err(f"Ditt konto får inte önska {what}. Be administratören.", 403)
    conn = db.connect()
    prev = conn.execute("SELECT status FROM requests WHERE user_id=? AND movie_id=?", (u["id"], row["id"])).fetchone()
    if prev and prev["status"] != "failed":
        return err("Du har redan önskat den här.", 409)
    q = accounts.quota(u)
    if q["limit"] and q["left"] == 0:
        when = time.strftime("%-d/%-m kl. %H:%M", time.localtime(q["next_free"])) if q["next_free"] else "om några dagar"
        return err(f"Du har använt dina {q['limit']} önskningar för veckan. Nästa blir ledig {when}.", 429)
    try:
        kind, arr_id, detail = await arr.add(row)
        status = "sent"
    except arr.ArrError as ex:
        kind, arr_id, detail, status = arr.kind_for(media), None, str(ex), "failed"
    except Exception as ex:  # noqa: BLE001
        log.warning("Önskan till Radarr/Sonarr misslyckades: %s", ex)
        kind, arr_id, detail, status = arr.kind_for(media), None, f"Kunde inte nå {arr.NAMES[arr.kind_for(media)]}.", "failed"
    conn.execute("""INSERT INTO requests(user_id,movie_id,status,detail,media_type,backend,arr_id,updated_at)
        VALUES(?,?,?,?,?,?,?,CURRENT_TIMESTAMP)
        ON CONFLICT(user_id,movie_id) DO UPDATE SET status=excluded.status, detail=excluded.detail,
        backend=excluded.backend, arr_id=excluded.arr_id, created_at=CURRENT_TIMESTAMP, updated_at=CURRENT_TIMESTAMP""",
                 (u["id"], row["id"], status, detail, media, kind, arr_id))
    conn.commit()
    requests_view.invalidate()
    log.info("Önskan från e-postkonto %s: %s -> %s (%s)", u["id"], row["title"], kind, status)
    return ok({"status": status, "detail": detail if u["is_admin"] else public_detail(status, detail)}, 200 if status != "failed" else 502)


_last_seerr_check = {}


@route("/api/local/requests", methods=("GET",))
async def local_requests_list(request):
    u, e = require_user(request)
    if e:
        return e
    conn = db.connect()
    # Hämta färsk status från Seerr för de önskningar som visas (högst var 30:e sekund)
    if config.request_backend() == "seerr" and time.time() - _last_seerr_check.get(u["id"], 0) > 30:
        _last_seerr_check[u["id"]] = time.time()
        rows = conn.execute(f"""SELECT r.id, r.movie_id, r.status, r.seerr_id, r.media_type, uu.plex_id
            FROM requests r JOIN users uu ON uu.id=r.user_id
            WHERE r.status != 'available' {'' if u['is_admin'] else 'AND r.user_id=%d' % int(u['id'])}""").fetchall()
        try:
            await asyncio.wait_for(plex.sync_requests(rows), timeout=8)
        except Exception as ex:  # noqa: BLE001
            log.info("Seerr-status kunde inte hämtas: %s", ex)
    where = "" if u["is_admin"] else "WHERE r.user_id=%d" % u["id"]   # admin ser allas, övriga sina egna
    rows = conn.execute(f"""SELECT r.*, u.username, m.title, m.year, m.poster_path FROM requests r
        JOIN users u ON u.id=r.user_id JOIN movies m ON m.id=r.movie_id {where} ORDER BY r.created_at DESC""").fetchall()
    return ok([{"id": r["id"], "movie_id": r["movie_id"], "title": r["title"], "year": r["year"],
                "poster_url": poster_url(r["poster_path"], "w185"), "status": r["status"], "detail": public_detail(r["status"], r["detail"]),
                "username": r["username"], "created_at": r["created_at"], "mine": r["user_id"] == u["id"]}
               for r in rows])


@route("/api/local/requests/view", methods=("GET",))
async def local_requests_view(request):
    u, e = require_user(request)
    if e:
        return e
    data = await requests_view.build(u, request.query_params.get("scope", "mine"))
    return ok(dict(data, reports=await bg.run_db(_request_reports, u, data["items"]),
                   downloads_tab=accounts.can_torrent(u) or _has_grab_shares(u["id"])))


def _request_reports(u, items):
    """Felanmälningar per önskan: {item-id: {status, reply, at}}. Användaren ser sina egna, admin allas.
    En öppen felanmälan markeras som åtgärdad när önskan finns i Plex."""
    ids = [i["id"] for i in items]
    if not ids:
        return {}
    conn = db.connect()
    done = {i["id"] for i in items if i.get("status") == "done"}
    out = {}
    q = ("SELECT id, request_key, status, reply, created_at FROM messages WHERE request_key IN (%s)"
         % ",".join("?" * len(ids)) + ("" if u["is_admin"] else " AND user_id=?") + " ORDER BY created_at")
    fixed = []
    for r in conn.execute(q, ids if u["is_admin"] else [*ids, u["id"]]):
        st = r["status"] or "open"
        if st == "open" and r["request_key"] in done:
            st = "fixed"
            fixed.append(r["id"])
        out[r["request_key"]] = {"status": st, "reply": r["reply"], "at": r["created_at"]}
    if fixed:
        conn.executemany("UPDATE messages SET status='fixed', reply_seen=0 WHERE id=?", [(i,) for i in fixed])
        conn.commit()
    return out


@route("/api/local/requests/item/{key}/report", methods=("POST",))
async def local_request_report(request):
    """Rapportera fel på en önskan som laddas ner (fastnat, fel fil, står still …). Hamnar hos admin under
    Meddelanden och som push-notis. Den som önskade, den den visas för, eller admin."""
    u, e = require_user(request)
    if e:
        return e
    key = request.path_params["key"]
    data = await requests_view.build(u, "all" if u["is_admin"] else "mine")
    it = next((i for i in data["items"] if i["id"] == key), None)
    if not it:
        return err("Önskan finns inte.", 404)
    if it.get("status") == "done":
        return err("Den finns redan i Plex. Rapportera problemet från titelns sida i stället.", 409)
    b = await body_json(request)
    text = str((b or {}).get("body") or "").strip()[:1000]
    return await bg.run_db(_save_request_report, u, it, text)


def _save_request_report(u, it, text):
    conn = db.connect()
    if conn.execute("SELECT 1 FROM messages WHERE request_key=? AND COALESCE(status,'open')='open'", (it["id"],)).fetchone():
        return err("Den är redan felanmäld – admin tittar på det.", 409)
    n = conn.execute("SELECT COUNT(*) FROM messages WHERE user_id=? AND created_at>?",
                     (u["id"], int(time.time()) - 86400)).fetchone()[0]
    if n >= 10:
        return err("Du har skickat många rapporter i dag. Försök igen i morgon.", 429)
    title = (it.get("title") or "Okänd titel") + (f" ({it['year']})" if it.get("year") else "")
    now = str(it.get("summary") or "").strip()
    body = PROBLEMS["request"] + (f"\nLäge: {now}" if now else "") + (f"\n{text}" if text else "")
    conn.execute("""INSERT INTO messages(user_id,username,category,body,created_at,movie_id,title,problem,status,request_key)
                    VALUES(?,?,?,?,?,?,?,?,'open',?)""",
                 (u["id"], u["username"], "problem", body, int(time.time()), it.get("movie_id"), title, "request", it["id"]))
    conn.commit()
    log.info("Önskan felanmäld av %s: %s", u["username"], title)
    webpush.notify_admins_bg("⚑ Fel på nedladdning: " + title,
                             f"{u['username']}: " + (text[:80] if text else now[:80] or "något är fel"),
                             "/meddelanden", f"reqrep-{it['id']}")
    return ok({"report": {"status": "open", "reply": None, "at": int(time.time())}})


@route("/api/local/wanted", methods=("GET",))
async def local_wanted(request):
    """Mest önskat: öppna önskningar sorterade på antal röster."""
    u, e = require_user(request)
    if e:
        return e
    return ok(wanted.listing(u))


@route("/api/local/wanted/{mid:int}/vote", methods=("POST", "DELETE"))
async def local_wanted_vote(request):
    u, e = require_user(request)
    if e:
        return e
    if rate_limited(request, "wanted-vote", 60, 300):
        return err("För många röster på kort tid. Vänta en stund.", 429)
    mid = request.path_params["mid"]
    good, msg = wanted.vote(u, mid, request.method == "POST")
    if not good:
        return err(msg, 409)
    return ok(wanted.summary(u, mid) or {"votes": 0, "voted": False, "requested": False})


@route("/api/local/requests/summary", methods=("GET",))
async def local_requests_summary(request):
    """Till menyn Requests: pågående (de tre senaste), antal och – för admin – antal för alla användare."""
    u, e = require_user(request)
    if e:
        return e
    try:
        mine = await requests_view.build(u, "mine")
    except Exception as ex:  # noqa: BLE001
        log.info("Requests-sammanfattning: %s", ex)
        return ok({"pending": [], "pending_count": 0, "mine": 0, "done": 0, "all": None, "is_admin": bool(u["is_admin"])})
    items = mine["items"]
    # Aktiva = allt som inte är klart, även "Problem" (t.ex. ingen bra version hittades – söker igen automatiskt).
    # Problem visas först så att de syns i menyn.
    pending = sorted((i for i in items if not i.get("done")), key=lambda i: 0 if i.get("failed") else 1)
    all_count = None
    if u["is_admin"]:
        try:
            all_count = len((await requests_view.build(u, "all"))["items"])
        except Exception:  # noqa: BLE001
            all_count = None
    return ok({"pending": [{"title": i["title"], "year": i.get("year"), "summary": i.get("summary"),
                            "progress": i.get("progress"), "url": i.get("url"), "media_type": i.get("media_type"),
                            "failed": bool(i.get("failed"))}
                           for i in pending[:3]],
               "pending_count": len(pending), "mine": len(items), "done": sum(1 for i in items if i.get("done")),
               "all": all_count, "is_admin": bool(u["is_admin"])})


async def _cancel_download(movie_row, others):
    """Stoppar nedladdningen i Radarr/Sonarr om titeln inte redan finns i Plex och ingen annan väntar på den."""
    if others:
        return "Nedladdningen fortsätter – någon annan har också önskat titeln."
    if db.connect().execute("SELECT 1 FROM plex_library WHERE tmdb_id=?", (movie_row["id"],)).fetchone():
        return None     # redan i Plex: rör inget
    try:
        kind, arr_id = await arr.find_id(movie_row)
        res = await arr.cancel(kind, arr_id) if arr_id else None
        return "nedladdningen stoppad" if res else None
    except (arr.ArrError, httpx.HTTPError, ValueError) as ex:
        log.info("Kunde inte stoppa nedladdningen: %s", ex)
        return "nedladdningen kunde inte stoppas"


async def _delete_request(u, key):
    """Tar bort en önskan. key = local-<id> eller seerr-<id>. Returnerar (ok, text)."""
    conn = db.connect()
    notes = []
    if key.startswith("local-") and key[6:].isdigit():
        r = conn.execute("SELECT * FROM requests WHERE id=?", (int(key[6:]),)).fetchone()
        if not r:
            return False, "Önskan finns inte."
        if not u["is_admin"] and r["user_id"] != u["id"]:
            return False, "Du kan bara ta bort dina egna önskningar."
        movie = _movie_row(r["movie_id"])
        owner = conn.execute("SELECT * FROM users WHERE id=?", (r["user_id"],)).fetchone()
        others = conn.execute("SELECT COUNT(*) FROM requests WHERE movie_id=? AND id!=? AND status!='failed'",
                              (r["movie_id"], r["id"])).fetchone()[0]
        if movie and r["status"] != "failed":
            if r["backend"] in ("radarr", "sonarr") or (config.request_backend() != "seerr" and r["status"] == "sent"):
                n = await _cancel_download(movie, others)
                if n:
                    notes.append(n)
            if r["status"] == "watchlist" or config.request_mode() == "watchlist":
                try:
                    if await plex.remove_from_watchlist(owner, movie):
                        notes.append("borttagen från din Plex-watchlist")
                except Exception as ex:  # noqa: BLE001
                    log.info("Watchlist: %s", ex)
        if r["status"] != "failed" and owner and not owner["is_admin"]:
            # Veckogränsen: en borttagen önskan räknas ändå (annars kan man önska, ta bort och önska igen)
            conn.execute("INSERT INTO removed_requests(user_id, created_at) VALUES(?,?)", (r["user_id"], r["created_at"]))
        conn.execute("DELETE FROM requests WHERE id=?", (r["id"],))
        conn.commit()
        return True, " · ".join(notes) or "Önskan borttagen"
    if key.startswith("req-") and key[4:].isdigit():
        key = "seerr-" + key[4:]
    if key.startswith("seerr-") and key[6:].isdigit():
        if config.request_backend() != "seerr":
            return False, "Önskan finns inte."
        q, all_q = await requests_view.seerr_request(u, key[6:])
        if not q:
            return False, "Önskan finns inte längre."
        if not u["is_admin"] and not q.get("_mine"):
            return False, "Du kan bara ta bort dina egna önskningar."
        media = q.get("media") or {}
        mtype = "tv" if (q.get("type") or media.get("mediaType")) == "tv" else "movie"
        lid = (db.TV_OFFSET if mtype == "tv" else 0) + int(media.get("tmdbId") or 0)
        site_rows = conn.execute("SELECT * FROM requests WHERE seerr_id=?", (int(key[6:]),)).fetchall()
        if not u["is_admin"] and any(x["user_id"] != u["id"] for x in site_rows):
            # Flera har önskat samma titel via sidan (samma önskan i Seerr): ta bara bort den här personens
            conn.execute("DELETE FROM requests WHERE seerr_id=? AND user_id=?", (int(key[6:]), u["id"]))
            conn.commit()
            return True, "Önskan borttagen – någon annan har också önskat titeln, så den ligger kvar för dem."
        async with plex._lan_client() as c:
            r = await c.delete(f"{config.SEERR_URL}/api/v1/request/{key[6:]}", headers=plex._seerr_headers())
        if r.status_code not in (200, 204, 404):
            log.warning("Borttagning av önskan %s: svar %s", key, r.status_code)
            return False, "Önskan kunde inte tas bort just nu. Försök igen om en stund."
        # Den som önskade: ta bort från Plex-watchlist (annars skapar Seerr önskan igen) och lokala spår
        who = q.get("requestedBy") or {}
        owner = conn.execute("SELECT * FROM users WHERE plex_id=?", (who.get("plexId"),)).fetchone() \
            if who.get("plexId") else None
        if site_rows:
            # Önskad via sidan (t.ex. genom den gemensamma Seerr-användaren): det är personen på sidan som äger den
            owner = conn.execute("SELECT * FROM users WHERE id=?", (site_rows[0]["user_id"],)).fetchone()
            conn.execute("DELETE FROM requests WHERE seerr_id=?", (int(key[6:]),))
            conn.commit()
        movie = _movie_row(lid)
        if movie:
            others = [x for x in all_q or [] if str(x.get("id")) != key[6:]
                      and ((x.get("media") or {}).get("tmdbId")) == media.get("tmdbId")
                      and (x.get("type") or (x.get("media") or {}).get("mediaType")) == q.get("type")]
            if media.get("status") in (2, 3) and q.get("status") == 2:   # godkänd och på väg
                n = await _cancel_download(movie, others)
                if n:
                    notes.append(n)
            if owner:
                try:
                    if await plex.remove_from_watchlist(owner, movie):
                        notes.append("borttagen från Plex-watchlist")
                except Exception as ex:  # noqa: BLE001
                    log.info("Watchlist: %s", ex)
        if owner:
            conn.execute("DELETE FROM requests WHERE user_id=? AND movie_id=?", (owner["id"], lid))
            conn.commit()
        return True, " · ".join(["Önskan borttagen", *notes])
    return False, "Okänd önskan."


_search_at = {}


@route("/api/local/requests/item/{key}/search", methods=("POST",))
async def local_request_search(request):
    """⟳ Sök igen: ny sökning efter titeln i bakgrunden (den som önskade eller admin)."""
    u, e = require_user(request)
    if e:
        return e
    key = request.path_params["key"]
    data = await requests_view.build(u, "all" if u["is_admin"] else "mine")
    it = next((i for i in data["items"] if i["id"] == key), None)
    if not it:
        return err("Önskan finns inte.", 404)
    if not u["is_admin"] and not it.get("mine"):
        return err("Du kan bara söka igen på dina egna önskningar.", 403)
    if not it.get("can_search"):
        return err("Det går inte att söka igen på den här just nu.", 409)
    if time.time() - _search_at.get(it["movie_id"], 0) < 60:
        return err("En sökning pågår redan. Vänta en minut.", 429)
    try:
        kind, aid = await requests_view._arr_id_for(it["media_type"], it["movie_id"])
        await arr.search(kind, aid)
    except Exception as ex:  # noqa: BLE001
        log.warning("Sök igen för %s misslyckades: %s", key, ex)
        return err("Sökningen kunde inte startas just nu. Försök igen om en stund.", 502)
    _search_at[it["movie_id"]] = time.time()
    conn = db.connect()
    conn.execute("INSERT INTO request_events(movie_id, user_id, kind, at) VALUES(?,?,?,?)",
                 (it["movie_id"], u["id"], "search", int(time.time())))
    conn.commit()
    requests_view.invalidate()
    return ok({"detail": "Söker igen – det kan ta några minuter."})


async def _admin_request_item(request):
    u, e = _require_admin(request)
    if e:
        return None, None, e
    key = request.path_params["key"]
    data = await requests_view.build(u, "all")
    it = next((i for i in data["items"] if i["id"] == key), None)
    if not it:
        return u, None, err("Önskan finns inte.", 404)
    return u, it, None


def _plex_lids(u):
    """Titlar (lokala id) som finns i biblioteken personen ser."""
    keys = _user_section_keys(u)
    if not keys:
        return set()
    conn = db.connect()
    return {r[0] for r in conn.execute(f"SELECT DISTINCT tmdb_id FROM plex_items WHERE tmdb_id IS NOT NULL AND "
                                       f"section_key IN ({','.join('?' * len(keys))})", list(keys))}


@route("/api/local/for-dig", methods=("GET",))
async def local_for_you(request):
    """För dig: rekommendationer utifrån det personen sett och betygsatt."""
    u, e = require_user(request)
    if e:
        return e
    lids = await asyncio.to_thread(_plex_lids, u)
    mode = "taste" if request.query_params.get("basis") == "taste" else "seen"
    res = await asyncio.to_thread(recs.for_user, u["id"], lids, mode)
    conn = db.connect()
    st = UserState(u["id"])
    # outside = bara utanför Plex (TMDB/IMDb), all = båda blandat
    secs = dict(res["sections"], outside=res["sections"]["request"])
    want = {"plex_movies": 24, "plex_tv": 24, "request": 18, "outside": 30, "all": 36}
    if request.query_params.get("compact"):
        want = {"plex_movies": 12, "plex_tv": 12, "request": 0, "outside": 0, "all": 0}
    out = {}
    ids = [x["id"] for k, v in secs.items() for x in v[:want[k]]]
    if res["cold"] and mode == "seen":
        ids += recs.popular(lids)
    rows = {r["id"]: r for r in conn.execute(f"SELECT * FROM movies WHERE id IN ({','.join('?' * len(ids))})", ids)} \
        if ids else {}
    becs = {x["because"] for v in secs.values() for x in v if x.get("because")}
    titles = {r[0]: r[1] for r in conn.execute(
        f"SELECT id, title FROM movies WHERE id IN ({','.join('?' * len(becs))})", list(becs))} if becs else {}

    def card(x):
        r = rows.get(x["id"])
        if not r:
            return None
        d = movie_card(r, st)
        d.update(url=f"/movies/{r['id']}", reason=x.get("reason"), because_url=f"/movies/{x['because']}"
                 if x.get("because") in titles else None, rating_key=st.plex.get(r["id"]))
        return d
    for k, n in want.items():
        items = [c for c in (card(x) for x in secs[k][:n]) if c]
        if k == "request":
            items = [c for c in items if accounts.can_request(u, c["media_type"]) and c["id"] not in st.requests]
        out[k] = items
    if res["cold"] and mode == "seen":
        out["popular"] = [c for c in (card({"id": i, "reason": None}) for i in recs.popular(lids)) if c]
    return ok({"sections": out, "cold": res["cold"], "seeds": res["seeds"]})


@route("/api/local/for-dig/hide", methods=("POST",))
def local_for_you_hide(request):
    """Inte intresserad (hidden=true) / ångra (hidden=false)."""
    u, e = require_user(request)
    if e:
        return e
    b = body_sync(request)
    try:
        mid = int(b.get("movie_id"))
    except (TypeError, ValueError):
        return err("Titeln saknas.", 400)
    conn = db.connect()
    if b.get("hidden", True):
        conn.execute("INSERT OR IGNORE INTO rec_hidden(user_id, movie_id, created_at) VALUES(?,?,?)",
                     (u["id"], mid, int(time.time())))
    else:
        conn.execute("DELETE FROM rec_hidden WHERE user_id=? AND movie_id=?", (u["id"], mid))
    conn.commit()
    recs.invalidate(u["id"])
    return ok({"ok": True})


@route("/api/local/stats", methods=("GET",))
async def local_stats(request):
    """Ditt filmår: tittarstatistik för inloggad användare. ?year=2026 eller ?year=all"""
    u, e = require_user(request)
    if e:
        return e
    y = request.query_params.get("year") or ""
    wy = stats.wrapped_year()
    year = None if y == "all" else (int(y) if y.isdigit() and 1990 < int(y) < 2200 else stats._local(time.time()).year)
    d = await asyncio.to_thread(stats.user_stats, u["id"], year)
    d["wrapped_year"] = wy
    d["name"] = u["username"]
    return ok(d)


@route("/api/local/admin/stats", methods=("GET",))
async def local_admin_stats(request):
    """Admin: statistik för alla. ?period=7|30|year"""
    u, e = _require_admin(request)
    if e:
        return e
    p, e = _stats_period(request)
    if e:
        return e
    return ok(await asyncio.to_thread(stats.admin_stats, *p))


def _stats_period(request):
    """?period=7|30|90|365|year|all|custom (&from=&to=) -> ((period, start, end), fel)."""
    period = request.query_params.get("period") or "30"
    start = end = None
    if period == "custom":
        try:
            start = datetime.date.fromisoformat(request.query_params.get("from") or "")
            end = datetime.date.fromisoformat(request.query_params.get("to") or "")
        except ValueError:
            return None, err("Välj ett giltigt start- och slutdatum.", 400)
        if end < start:
            return None, err("Slutdatumet kan inte vara före startdatumet.", 400)
    elif period not in ("7", "30", "90", "365", "year", "all"):
        period = "30"
    return (period, start, end), None


@route("/api/local/lifecycle/shelf", methods=("GET",))
async def local_lifecycle_shelf(request):
    """Library lifecycle: hyllan "Försvinner snart" (alla inloggade)."""
    u, e = require_user(request)
    if e:
        return e
    return ok({"items": await asyncio.to_thread(lifecycle.shelf)})


@route("/api/local/lifecycle/keep", methods=("POST",))
async def local_lifecycle_keep(request):
    """Behåll en titel på hyllan: film = filmen, avsnitt = hela serien (alla inloggade)."""
    u, e = require_user(request)
    if e:
        return e
    b = await body_json(request)
    kind = b.get("kind")
    try:
        item_id = int(b.get("id"))
    except (TypeError, ValueError):
        return err("Ogiltig titel.", 400)
    if kind not in ("movie", "episode", "series"):
        return err("Ogiltig titel.", 400)
    try:
        await asyncio.to_thread(lifecycle.keep, kind, item_id, u["username"] or f"#{u['id']}")
    except lifecycle.LifecycleError as ex:
        return err(str(ex), 404)
    log.info("Library lifecycle: %s behåller %s %s", u["username"], kind, item_id)
    return ok({"items": await asyncio.to_thread(lifecycle.shelf)})


@route("/api/local/admin/lifecycle", methods=("GET", "POST"))
async def local_admin_lifecycle(request):
    """Admin: Library lifecycle – regler, skarpt läge, status, behållna titlar."""
    u, e = _require_admin(request)
    if e:
        return e
    if request.method == "GET":
        out = await asyncio.to_thread(lifecycle.admin_payload)
        try:
            out["tags"] = await lifecycle.all_tags()
        except Exception:  # noqa: BLE001
            out["tags"] = []
        return ok(out)
    b = await body_json(request)
    s = lifecycle.settings()
    if "enabled" in b:
        s["enabled"] = bool(b["enabled"])
        if not s["enabled"] and s["act"]:
            s["act"] = False
            await asyncio.to_thread(lifecycle.clear_shelf)
    if "rules" in b:
        if s["act"]:
            return err("Reglerna är låsta medan skarpt läge är på. Stäng av det först.", 409)
        s["rules"] = lifecycle.clean_rules(b["rules"])
    start = False
    if "act" in b:
        want = bool(b["act"])
        if want and not s["act"]:
            if not s["enabled"]:
                return err("Slå på Library lifecycle först.", 409)
            if not lifecycle.any_rule(s["rules"]):
                return err("Slå på minst en regel först.", 409)
            if s["dry_key"] != lifecycle.rules_key(s["rules"]):
                return err("Gör en provkörning med reglerna som de är nu först.", 409)
            start = True
        elif not want and s["act"]:
            await asyncio.to_thread(lifecycle.clear_shelf)
        s["act"] = want
    lifecycle.save_settings(s)
    log.info("Library lifecycle ändrat av %s: på=%s skarpt=%s", u["username"], s["enabled"], s["act"])
    if start:
        res = await lifecycle.run(force=True)
        if res.get("error"):
            out = await asyncio.to_thread(lifecycle.admin_payload)
            out["notice"] = res["error"]
            return ok(out)
    return ok(await asyncio.to_thread(lifecycle.admin_payload))


@route("/api/local/admin/lifecycle/dry-run", methods=("POST",))
async def local_admin_lifecycle_dry(request):
    """Admin: sparar reglerna och visar vad de skulle lägga på hyllan. Ändrar inget annat."""
    u, e = _require_admin(request)
    if e:
        return e
    b = await body_json(request)
    s = lifecycle.settings()
    if "rules" in b and not s["act"]:
        s["rules"] = lifecycle.clean_rules(b["rules"])
    elif isinstance(b.get("rules"), dict):
        s["rules"]["dry_ignore_keeps"] = bool(b["rules"].get("dry_ignore_keeps"))   # påverkar bara provkörningen
    if not lifecycle.any_rule(s["rules"]):
        return err("Slå på minst en regel först.", 409)
    try:
        items = await lifecycle.dry_run(s["rules"])
    except (httpx.HTTPError, ValueError, arr.ArrError) as ex:
        return err(f"Radarr/Sonarr svarade inte: {ex}", 502)
    s["dry_key"] = lifecycle.rules_key(s["rules"])
    lifecycle.save_settings(s)
    return ok({"items": items, "limit": lifecycle.MAX_PER_RUN, "grace_days": s["rules"]["grace_days"],
               "watch_fresh": lifecycle.watch_fresh(), "rules": s["rules"]})


@route("/api/local/admin/lifecycle/keep", methods=("POST",))
async def local_admin_lifecycle_keep(request):
    """Admin: behåll en film eller hel serie direkt från provkörningen."""
    u, e = _require_admin(request)
    if e:
        return e
    b = await body_json(request)
    try:
        item_id = int(b.get("id"))
        await asyncio.to_thread(lifecycle.keep_direct, b.get("kind"), item_id, str(b.get("title") or ""),
                                u["username"] or f"#{u['id']}")
    except (TypeError, ValueError, lifecycle.LifecycleError):
        return err("Ogiltig titel.", 400)
    return ok(await asyncio.to_thread(lifecycle.admin_payload))


@route("/api/local/admin/lifecycle/unkeep", methods=("POST",))
async def local_admin_lifecycle_unkeep(request):
    """Admin: sluta behålla en film eller serie."""
    u, e = _require_admin(request)
    if e:
        return e
    b = await body_json(request)
    try:
        item_id = int(b.get("id"))
    except (TypeError, ValueError):
        return err("Ogiltig titel.", 400)
    if b.get("kind") not in ("movie", "series"):
        return err("Ogiltig titel.", 400)
    await asyncio.to_thread(lifecycle.unkeep, b["kind"], item_id)
    return ok(await asyncio.to_thread(lifecycle.admin_payload))


@route("/api/local/admin/stats/home", methods=("GET",))
async def local_admin_stats_home(request):
    """Admin: översikten (topplistor, senast sett, bibliotek, nyligen tillagt)."""
    u, e = _require_admin(request)
    if e:
        return e
    p, e = _stats_period(request)
    if e:
        return e
    return ok(await asyncio.to_thread(stats.home, *p))


@route("/api/local/admin/stats/graphs", methods=("GET",))
async def local_admin_stats_graphs(request):
    """Admin: graferna. &user=<id> för en användare."""
    u, e = _require_admin(request)
    if e:
        return e
    p, e = _stats_period(request)
    if e:
        return e
    uid = request.query_params.get("user")
    uid = int(uid) if uid and uid.isdigit() else None
    return ok(await asyncio.to_thread(stats.graphs, *p, uid))


@route("/api/local/admin/stats/activity", methods=("GET",))
async def local_admin_stats_activity(request):
    """Admin: pågående uppspelningar i Plex (Tittar just nu)."""
    u, e = _require_admin(request)
    if e:
        return e
    sessions = await activity.current()
    return ok({"sessions": sessions, "bandwidth": sum(s["bandwidth"] or 0 for s in sessions),
               "transcodes": sum(1 for s in sessions if s["decision"] == "transcode"),
               "polling": config.ACTIVITY_POLL_SECONDS > 0})


@route("/api/local/admin/stats/sync", methods=("POST",))
async def local_admin_stats_sync(request):
    """Admin: hämta ny tittarhistorik från Plex nu."""
    u, e = _require_admin(request)
    if e:
        return e
    try:
        n = await stats.sync_history()
    except Exception as ex:  # noqa: BLE001
        log.warning("Synk av tittarhistorik misslyckades: %s", ex)
        return err("Kunde inte hämta historiken från Plex.", 502)
    return ok({"added": n})


@route("/api/local/admin/tautulli", methods=("GET",))
def local_admin_tautulli(request):
    """Admin: status för importen från Tautulli."""
    u, e = _require_admin(request)
    if e:
        return e
    from . import tautulli_import
    return ok(tautulli_import.status())


@route("/api/local/admin/tautulli", methods=("POST",))
async def local_admin_tautulli_start(request):
    """Admin: läs in Tautullis tittarhistorik i statistiken. {url, key} – nyckeln sparas inte."""
    u, e = _require_admin(request)
    if e:
        return e
    from . import tautulli_import
    body = await body_json(request) or {}
    try:
        tautulli_import.start(body.get("url"), body.get("key"))
    except tautulli_import.TautulliError as ex:
        return err(str(ex), 400)
    return ok(tautulli_import.status())


@route("/api/local/requests/share-users", methods=("GET",))
def local_request_share_users(request):
    """Admin: användare som ett önskemål kan visas för."""
    u, e = _require_admin(request)
    if e:
        return e
    rows = db.connect().execute("""SELECT id, username, email FROM users WHERE id<>? AND COALESCE(disabled,0)=0
                                   AND COALESCE(blocked,0)=0 ORDER BY LOWER(username)""", (u["id"],)).fetchall()
    return ok([{"id": r["id"], "name": r["username"], "email": r["email"]} for r in rows])


@route("/api/local/requests/item/{key}/share", methods=("POST",))
async def local_request_share(request):
    """Admin: visa önskan för andra användare (under deras Mina önskemål). Inget skickas i deras namn.
    body: {"user_ids": [..]} – ersätter listan."""
    u, it, e = await _admin_request_item(request)
    if e:
        return e
    b = await body_json(request)
    ids = b.get("user_ids")
    if not isinstance(ids, list) or not all(isinstance(i, int) for i in ids) or len(ids) > 200:
        return err("Välj användare.", 400)
    conn = db.connect()
    valid = {r[0] for r in conn.execute("SELECT id FROM users WHERE COALESCE(disabled,0)=0")}
    ids = sorted({i for i in ids if i in valid and i != u["id"]})
    now = int(time.time())
    with conn:
        conn.execute("DELETE FROM request_shares WHERE item_key=?" + (
            f" AND user_id NOT IN ({','.join('?' * len(ids))})" if ids else ""), (it["id"], *ids))
        conn.executemany("INSERT OR IGNORE INTO request_shares(item_key, user_id, created_by, created_at) VALUES(?,?,?,?)",
                         [(it["id"], i, u["id"], now) for i in ids])
    requests_view.invalidate()
    sw = [{"id": r[0], "name": r[1]} for r in conn.execute(
        f"SELECT id, username FROM users WHERE id IN ({','.join('?' * len(ids))}) ORDER BY LOWER(username)", ids)] if ids else []
    log.info("%s visar önskan %s för: %s", u["username"], it["id"], ", ".join(x["name"] for x in sw) or "ingen")
    return ok({"shared_with": sw})


@route("/api/local/requests/item/{key}/plex-scan", methods=("POST",))
async def local_request_plex_scan(request):
    """Admin: tvinga en genomsökning av Plex-biblioteket för den här önskan (filmer eller serier)."""
    u, it, e = await _admin_request_item(request)
    if e:
        return e
    if not plex.configured():
        return err("Plex är inte inställt.", 409)
    if time.time() - _search_at.get(("plex", it["movie_id"]), 0) < 60:
        return err("En genomsökning pågår redan. Vänta en minut.", 429)
    _search_at[("plex", it["movie_id"])] = time.time()
    try:
        found = await asyncio.wait_for(plex.scan_now(it["movie_id"], it["media_type"]), timeout=90)
    except Exception as ex:  # noqa: BLE001
        log.warning("Genomsökning av Plex för %s misslyckades: %s", it["id"], ex)
        return err("Genomsökningen kunde inte startas just nu.", 502)
    requests_view.invalidate()
    return ok({"found": found, "detail": "Hittad – finns nu i Plex." if found else
               "Plex söker igenom biblioteket. Sidan fortsätter leta var 5:e minut i en timme. "
               "Hittas den inte kan du koppla den till rätt titel för hand."})


@route("/api/local/requests/item/{key}/plex-candidates", methods=("GET",))
async def local_request_plex_candidates(request):
    """Admin: titlar i Plex-biblioteket som önskan kan kopplas till."""
    u, it, e = await _admin_request_item(request)
    if e:
        return e
    asked = (request.query_params.get("q") or "").strip()
    q = asked or (it.get("title") or "").strip()
    queries = [q]
    if not asked:   # första sökningen: prova även originaltiteln (Plex kan ha titeln på ett annat språk)
        row = db.connect().execute("SELECT original_title FROM movies WHERE id=?", (it["movie_id"],)).fetchone()
        orig = ((row and row["original_title"]) or "").strip()
        if orig and orig.lower() != q.lower():
            queries.append(orig)
    kind = "show" if it["media_type"] == "tv" else "movie"
    res, seen = [], set()
    if "/library/metadata/" in asked or "%2Flibrary%2Fmetadata%2F" in asked:
        # Inklistrad länk från Plex: visa just den titeln
        try:
            hit = await plex.item_from_url(asked)
        except ValueError as ex:
            return err(str(ex), 400)
        except Exception as ex:  # noqa: BLE001
            log.warning("Uppslag av Plex-länk misslyckades: %s", ex)
            return err("Kunde inte nå Plex just nu.", 502)
        if hit and hit["type"] not in ("movie", "show"):
            return err("Länken pekar inte på en film eller serie. Öppna själva filmen/serien i Plex och kopiera länken.", 400)
        queries = []
        res = [hit] if hit else []
        q = "länken"
    try:
        for qq in queries:
            for r in await plex.search_library(qq, kind):
                if r["rating_key"] not in seen:
                    seen.add(r["rating_key"])
                    res.append(r)
    except Exception as ex:  # noqa: BLE001
        log.warning("Sökning i Plex misslyckades: %s", ex)
        return err("Kunde inte söka i Plex just nu.", 502)
    for r in res:
        r["thumb"] = f"/api/local/plex/thumb/{r['rating_key']}" if r["thumb"] else None
        r["current"] = r.pop("linked_to") == it["movie_id"]
    return ok({"query": q, "results": res})


@route("/api/local/movies/{mid:int}/plex-candidates", methods=("GET",))
async def local_movie_plex_candidates(request):
    """Admin, på film-/seriesidan: titlar i Plex som titeln kan kopplas till (titel, originaltitel eller Plex-länk)."""
    u, e = _require_admin(request)
    if e:
        return e
    mid = request.path_params["mid"]
    row = db.connect().execute("SELECT title, original_title, media_type FROM movies WHERE id=?", (mid,)).fetchone()
    if not row:
        return err("Titeln finns inte.", 404)
    asked = (request.query_params.get("q") or "").strip()
    q = asked or (row["title"] or "").strip()
    queries = [q]
    orig = (row["original_title"] or "").strip()
    if not asked and orig and orig.lower() != q.lower():
        queries.append(orig)
    kind = "show" if (row["media_type"] == "tv" or mid > db.TV_OFFSET) else "movie"
    res, seen = [], set()
    if "/library/metadata/" in asked or "%2Flibrary%2Fmetadata%2F" in asked:
        try:
            hit = await plex.item_from_url(asked)
        except ValueError as ex:
            return err(str(ex), 400)
        except Exception as ex:  # noqa: BLE001
            log.warning("Uppslag av Plex-länk misslyckades: %s", ex)
            return err("Kunde inte nå Plex just nu.", 502)
        queries, res, q = [], [hit] if hit else [], "länken"
    try:
        for qq in queries:
            for r in await plex.search_library(qq, kind):
                if r["rating_key"] not in seen:
                    seen.add(r["rating_key"])
                    res.append(r)
    except Exception as ex:  # noqa: BLE001
        log.warning("Sökning i Plex misslyckades: %s", ex)
        return err("Kunde inte söka i Plex just nu.", 502)
    conn = db.connect()
    for r in res:
        r["thumb"] = f"/api/local/plex/thumb/{r['rating_key']}" if r.get("thumb") else None
        linked = r.pop("linked_to", None)
        r["current"] = linked == mid
        other = conn.execute("SELECT title, year FROM movies WHERE id=?", (linked,)).fetchone() if linked and linked != mid else None
        r["linked_other"] = (other["title"] + (f" ({other['year']})" if other["year"] else "")) if other else None
    return ok({"query": q, "results": res})


@route("/api/local/movies/{mid:int}/plex-link", methods=("POST",))
async def local_movie_plex_link(request):
    """Admin, på film-/seriesidan: koppla titeln till en titel i Plex. Gäller även efter kommande synkar."""
    u, e = _require_admin(request)
    if e:
        return e
    mid = request.path_params["mid"]
    if not db.connect().execute("SELECT 1 FROM movies WHERE id=?", (mid,)).fetchone():
        return err("Titeln finns inte.", 404)
    rk = str((await body_json(request)).get("rating_key") or "").strip()
    if not plex.valid_rk(rk):
        return err("Välj en titel i Plex.", 400)
    try:
        res = await plex.link_item(rk, mid)
    except ValueError as ex:
        return err(str(ex), 400)
    except Exception as ex:  # noqa: BLE001
        log.warning("Koppling till Plex misslyckades: %s", ex)
        return err("Kunde inte nå Plex just nu.", 502)
    log.info("%s kopplade titel %s till Plex-titel %s", u["username"], mid, rk)
    requests_view.invalidate()
    return ok({"detail": f"Kopplad till {res['title']}" + (f" ({res['year']})" if res.get("year") else "") + " i Plex."})


@route("/api/local/requests/item/{key}/plex-link", methods=("POST",))
async def local_request_plex_link(request):
    """Admin: koppla önskan till en befintlig titel i Plex-biblioteket."""
    u, it, e = await _admin_request_item(request)
    if e:
        return e
    rk = str((await body_json(request)).get("rating_key") or "").strip()
    if not plex.valid_rk(rk):
        return err("Välj en titel i Plex.", 400)
    try:
        res = await plex.link_item(rk, it["movie_id"])
    except ValueError as ex:
        return err(str(ex), 400)
    except Exception as ex:  # noqa: BLE001
        log.warning("Koppling till Plex misslyckades: %s", ex)
        return err("Kunde inte nå Plex just nu.", 502)
    log.info("%s kopplade önskan %s till Plex-titel %s", u["username"], it["id"], rk)
    requests_view.invalidate()
    return ok({"detail": f"Kopplad till {res['title']}" + (f" ({res['year']})" if res.get("year") else "") + " i Plex."})


def _require_torrent(request):
    """Menyn Nytt: administratörer och konton med behörigheten torrent."""
    u, e = require_user(request)
    if e:
        return None, e
    if not accounts.can_torrent(u):
        return None, err("Du har inte behörighet till Nytt.", 403)
    return u, None


@route("/api/local/torrents", methods=("GET",))
async def local_torrents(request):
    """Nytt: inläggen från RSS-flödena, ihopslagna och nyast först."""
    u, e = _require_torrent(request)
    if e:
        return e
    if not torrents.configured():
        return ok({"configured": False, "items": [], "errors": [],
                   "qbittorrent": bool(config.QBITTORRENTS and any(q["url"] for q in config.QBITTORRENTS))})
    force = request.query_params.get("refresh") == "1"
    rows, errors = await torrents.items(force=force)
    items = await bg.run_db(torrents.public, rows, u)      # titelmatchningen läser mycket i databasen: inte i event loopen
    looking = torrents.queue_lookup([r for r, it in zip(rows, items) if not it["url"]])
    return ok({"configured": True, "items": items, "looking_up": looking, "errors": errors if u["is_admin"] else
               (["Ett av flödena kunde inte hämtas just nu."] if errors else []),
               "feeds": len(config.TORRENT_FEEDS),
               "qbittorrent": bool(config.QBITTORRENTS and any(q["url"] for q in config.QBITTORRENTS)),
               "radarr": arr.configured("radarr"), "sonarr": arr.configured("sonarr"),
               "categories": {"movie": config.TORRENT_CATEGORY_MOVIES, "tv": config.TORRENT_CATEGORY_TV}})


@route("/api/local/torrents/{item_id}/download", methods=("POST",))
async def local_torrent_download(request):
    """Nytt: Ladda ner – qBittorrent (kategori radarr/sonarr) och sedan Radarr/Sonarr."""
    u, e = _require_torrent(request)
    if e:
        return e
    item_id = request.path_params["item_id"]
    if not re.fullmatch(r"[0-9a-f]{16}", item_id or ""):
        return err("Okänt inlägg.", 400)
    if rate_limited(request, "torrent-dl", 20, 600):
        return err("För många nedladdningar på kort tid. Vänta en stund.", 429)
    okk, text = await torrents.download(item_id, u)
    if not okk:
        return err(text, 409 if "redan" in text else 502)
    return ok({"detail": text})


@route("/api/local/torrents/downloads/{item_id}/report", methods=("POST",))
def local_torrent_report(request):
    """Felanmäl en nedladdning som fastnat (t.ex. i Radarr/Sonarr och behöver importeras för hand). Hamnar hos admin
    under Meddelanden och som push-notis."""
    u, e = _require_torrent(request)
    if e:
        return e
    item_id = request.path_params["item_id"]
    if not re.fullmatch(r"[0-9a-f]{16}", item_id or ""):
        return err("Okänd nedladdning.", 400)
    conn = db.connect()
    g = conn.execute("SELECT * FROM torrent_grabs WHERE item_id=?", (item_id,)).fetchone()
    if not g or (g["user_id"] != u["id"] and not u["is_admin"]):
        return err("Nedladdningen finns inte.", 404)
    if g["status"] == "done":
        return err("Den finns redan i Plex.", 409)
    if conn.execute("SELECT 1 FROM messages WHERE grab_id=? AND COALESCE(status,'open')='open'", (item_id,)).fetchone():
        return err("Den är redan felanmäld – admin tittar på det.", 409)
    n = conn.execute("SELECT COUNT(*) FROM messages WHERE user_id=? AND created_at>?",
                     (u["id"], int(time.time()) - 86400)).fetchone()[0]
    if n >= 10:
        return err("Du har skickat många rapporter i dag. Försök igen i morgon.", 429)
    text = str((body_sync(request) or {}).get("body") or "").strip()[:1000]
    title, mid = torrents.grab_report_title(g)
    body = PROBLEMS["import"] + "\nNedladdning: " + (g["title"] or "") + (f"\n{text}" if text else "")
    conn.execute("""INSERT INTO messages(user_id,username,category,body,created_at,movie_id,title,problem,status,grab_id)
                    VALUES(?,?,?,?,?,?,?,?,'open',?)""",
                 (u["id"], u["username"], "problem", body, int(time.time()), mid, title, "import", item_id))
    conn.commit()
    log.info("Nedladdning felanmäld av %s: %s", u["username"], title)
    webpush.notify_admins_bg("⚑ Nedladdning har fastnat: " + title,
                             f"{u['username']}: behöver läggas till för hand" + (f" – {text[:80]}" if text else ""),
                             "/meddelanden", f"grab-{item_id}")
    return ok({"report": {"status": "open", "reply": None, "at": int(time.time())}})


@route("/api/local/torrents/downloads", methods=("GET",))
async def local_torrent_downloads(request):
    """Önskemål → Nedladdningar: status för det som laddats ner från Torrents (admin ser alla, andra sina egna
    och de som admin visat för dem)."""
    u, e = require_user(request)
    if e:
        return e
    if not accounts.can_torrent(u) and not _has_grab_shares(u["id"]):
        return err("Du har inte behörighet till Nytt.", 403)
    return ok({"items": await torrents.grab_status(u), "is_admin": bool(u["is_admin"])})


def _has_grab_shares(user_id):
    return db.connect().execute("SELECT 1 FROM request_shares WHERE item_key LIKE 'grab:%' AND user_id=? LIMIT 1",
                                (user_id,)).fetchone() is not None


def _grab_row(item_id):
    return db.connect().execute("SELECT * FROM torrent_grabs WHERE item_id=?", (item_id,)).fetchone()


@route("/api/local/torrents/downloads/{item_id}", methods=("DELETE",))
def local_torrent_download_delete(request):
    """Ta bort en nedladdning ur listan (den som skickade den, eller admin). Filen ligger kvar i Plex/qBittorrent."""
    u, e = require_user(request)
    if e:
        return e
    g = _grab_row(request.path_params["item_id"])
    if not g or not (u["is_admin"] or g["user_id"] == u["id"]):
        return err("Hittar inte nedladdningen.", 404)
    conn = db.connect()
    with conn:
        conn.execute("DELETE FROM torrent_grabs WHERE item_id=?", (g["item_id"],))
        conn.execute("DELETE FROM request_shares WHERE item_key=?", ("grab:" + g["item_id"],))
    log.info("%s tog bort nedladdningen %s ur listan", u["username"], g["title"])
    return ok({"detail": "Borttagen ur listan."})


@route("/api/local/torrents/downloads/{item_id}/share", methods=("POST",))
async def local_torrent_download_share(request):
    """Admin: visa en nedladdning för andra användare (under deras Önskemål → Nedladdningar).
    body: {"user_ids": [..]} – ersätter listan."""
    u, e = _require_admin(request)
    if e:
        return e
    g = _grab_row(request.path_params["item_id"])
    if not g:
        return err("Hittar inte nedladdningen.", 404)
    b = await body_json(request)
    ids = b.get("user_ids")
    if not isinstance(ids, list) or not all(isinstance(i, int) for i in ids) or len(ids) > 200:
        return err("Välj användare.", 400)
    conn = db.connect()
    valid = {r[0] for r in conn.execute("SELECT id FROM users WHERE COALESCE(disabled,0)=0")}
    ids = sorted({i for i in ids if i in valid and i != u["id"] and i != g["user_id"]})
    key, now = "grab:" + g["item_id"], int(time.time())
    with conn:
        conn.execute("DELETE FROM request_shares WHERE item_key=?" + (
            f" AND user_id NOT IN ({','.join('?' * len(ids))})" if ids else ""), (key, *ids))
        conn.executemany("INSERT OR IGNORE INTO request_shares(item_key, user_id, created_by, created_at) VALUES(?,?,?,?)",
                         [(key, i, u["id"], now) for i in ids])
    sw = [{"id": r[0], "name": r[1]} for r in conn.execute(
        f"SELECT id, username FROM users WHERE id IN ({','.join('?' * len(ids))}) ORDER BY LOWER(username)", ids)] if ids else []
    log.info("%s visar nedladdningen %s för: %s", u["username"], g["title"], ", ".join(x["name"] for x in sw) or "ingen")
    return ok({"shared_with": sw})


TOUR_STEPS = ("welcome", "dilemma", "movies", "tv", "lists", "requests", "plex", "foryou", "random", "search", "profile",
              "filmar", "notify", "report", "admin", "done")


def _tour_texts():
    try:
        d = json.loads(db.get_meta("tour_texts") or "{}")
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


@route("/api/local/tour-texts", methods=("GET",))
def local_tour_texts(request):
    """Välkomstguidens egna texter (det admin ändrat; resten är standardtexter i tour.js)."""
    u, e = require_user(request)
    if e:
        return e
    return ok({"texts": _tour_texts()})


@route("/api/local/admin/settings/tour-texts", methods=("GET", "PUT"))
def admin_tour_texts(request):
    """Admin: ändra rubrik och text i välkomstguidens rutor. Tom rubrik/text = standardtexten."""
    u, e = _require_admin(request)
    if e:
        return e
    if request.method == "PUT":
        b = (body_sync(request)).get("texts") or {}
        if not isinstance(b, dict):
            return err("Fel format.", 400)
        out = {}
        for k, v in b.items():
            if k not in TOUR_STEPS or not isinstance(v, dict):
                continue
            t = str(v.get("title") or "").strip()[:80]
            x = str(v.get("text") or "").strip()[:700]
            if t or x:
                out[k] = {k2: v2 for k2, v2 in (("title", t), ("text", x)) if v2}
        db.set_meta("tour_texts", json.dumps(out, ensure_ascii=False))
    return ok({"texts": _tour_texts()})


MSG_CATEGORIES = {"bug": "Fel på sidan", "idea": "Idé eller önskemål", "question": "Fråga", "other": "Annat"}
MSG_LABELS = dict(MSG_CATEGORIES, problem="Problem med titel")
PROBLEMS = {"play": "Spelar inte", "video": "Fel på bilden", "audio": "Fel på ljudet", "subs": "Undertexter saknas eller är fel",
            "wrong": "Fel film eller avsnitt", "quality": "Dålig kvalitet", "missing": "Avsnitt saknas", "other": "Annat",
            "import": "Nedladdningen har fastnat – behöver läggas till för hand",
            "request": "Fel på nedladdningen av en önskan"}
REPORT_STATUS = {"open": "Rapporterad", "fixed": "Åtgärdad", "wontfix": "Går inte att åtgärda"}


def _msg_json(r, admin=False):
    d = {"id": r["id"], "category": r["category"], "category_label": MSG_LABELS.get(r["category"], "Annat"),
         "body": r["body"], "created_at": r["created_at"], "reply": r["reply"], "replied_at": r["replied_at"],
         "read": bool(r["read_at"])}
    if r["category"] == "problem":
        st = r["status"] or "open"
        mid = r["movie_id"]
        d.update(movie_id=mid, title=r["title"],
                 url=(f"/tv/{mid - db.TV_OFFSET}" if mid >= db.TV_OFFSET else f"/movies/{mid}") if mid else None,
                 problem=r["problem"], problem_label=PROBLEMS.get(r["problem"], "Annat"), status=st,
                 status_label=REPORT_STATUS.get(st, st))
    if admin:
        d["username"] = r["username"]
        d["user_id"] = r["user_id"]
    else:
        if r["category"] == "problem" and r["problem"] == "import":     # releasenamnet visas bara för admin
            d["body"] = "\n".join(x for x in (r["body"] or "").split("\n") if not x.startswith("Nedladdning: "))
        d["reply_new"] = bool(r["reply"] or (r["category"] == "problem" and (r["status"] or "open") != "open")) \
            and not r["reply_seen"]
    return d


@route("/api/local/messages", methods=("GET", "POST"))
def local_messages(request):
    """Kontaktformuläret: skicka ett meddelande till admin / se sina egna meddelanden och svar."""
    u, e = require_user(request)
    if e:
        return e
    conn = db.connect()
    if request.method == "POST":
        b = body_sync(request)
        body = str(b.get("body") or "").strip()
        cat = b.get("category") if b.get("category") in MSG_CATEGORIES else "other"
        if len(body) < 3:
            return err("Skriv ett meddelande.", 400)
        if len(body) > 2000:
            return err("Meddelandet får vara högst 2000 tecken.", 400)
        n = conn.execute("SELECT COUNT(*) FROM messages WHERE user_id=? AND created_at>?",
                         (u["id"], int(time.time()) - 86400)).fetchone()[0]
        if n >= 10:
            return err("Du har skickat många meddelanden i dag. Försök igen i morgon.", 429)
        conn.execute("INSERT INTO messages(user_id,username,category,body,created_at) VALUES(?,?,?,?,?)",
                     (u["id"], u["username"], cat, body, int(time.time())))
        conn.commit()
        log.info("Nytt meddelande från %s (%s)", u["username"], cat)
    rows = conn.execute("SELECT * FROM messages WHERE user_id=? ORDER BY created_at DESC LIMIT 50", (u["id"],)).fetchall()
    out = [_msg_json(r) for r in rows]
    if request.method == "GET" and request.query_params.get("seen") == "1":
        conn.execute("UPDATE messages SET reply_seen=1 WHERE user_id=? AND (reply IS NOT NULL OR (category='problem' AND COALESCE(status,'open')<>'open'))", (u["id"],))
        conn.commit()
    return ok({"messages": out, "categories": MSG_CATEGORIES})


@route("/api/local/reports", methods=("GET", "POST"))
def local_reports(request):
    """Rapportera problem med en titel i Plex (hamnar hos admin under Meddelanden).
    POST {movie_id, rating_key?, problem, body?}. GET ?movie_id= -> egna rapporter för titeln."""
    u, e = require_user(request)
    if e:
        return e
    conn = db.connect()
    if request.method == "GET":
        mid = request.query_params.get("movie_id") or ""
        problems = {k: v for k, v in PROBLEMS.items() if k not in ("import", "request")}   # rapporteras från Önskemål
        if not mid.isdigit():
            return ok({"problems": problems, "reports": []})
        rows = conn.execute("""SELECT * FROM messages WHERE user_id=? AND category='problem' AND movie_id=?
                               ORDER BY created_at DESC LIMIT 10""", (u["id"], int(mid))).fetchall()
        return ok({"problems": problems, "reports": [_msg_json(r) for r in rows]})
    b = body_sync(request)
    rk = str(b.get("rating_key") or "")
    rk = rk if plex.valid_rk(rk) else None
    try:
        mid = int(b.get("movie_id"))
    except (TypeError, ValueError):
        mid = None
    from_player = mid is None
    if mid is None and rk:          # från spelaren: titel-id i Plex (film, eller serien för ett avsnitt)
        keys = [rk] + [str(k) for k in (b.get("show_rating_key"),) if k and plex.valid_rk(str(k))]
        row = conn.execute(f"SELECT tmdb_id FROM plex_items WHERE rating_key IN ({','.join('?' * len(keys))}) "
                           "AND tmdb_id IS NOT NULL LIMIT 1", keys).fetchone()
        mid = row[0] if row else None
    movie = conn.execute("SELECT id, title, year FROM movies WHERE id=?", (mid,)).fetchone() if mid else None
    if not movie and not rk:
        return err("Titeln finns inte.", 404)
    mid = movie["id"] if movie else None
    problem = b.get("problem") if b.get("problem") in PROBLEMS and b.get("problem") not in ("import", "request") else None
    if not problem:
        return err("Välj vad som är fel.", 400)
    text = str(b.get("body") or "").strip()[:1000]
    if problem == "other" and len(text) < 3:
        return err("Beskriv kort vad som är fel.", 400)
    n = conn.execute("SELECT COUNT(*) FROM messages WHERE user_id=? AND created_at>?",
                     (u["id"], int(time.time()) - 86400)).fetchone()[0]
    if n >= 10:
        return err("Du har skickat många rapporter i dag. Försök igen i morgon.", 429)
    if conn.execute("""SELECT 1 FROM messages WHERE user_id=? AND category='problem' AND (movie_id=? OR rating_key=?)
                       AND problem=? AND COALESCE(status,'open')='open'""", (u["id"], mid, rk, problem)).fetchone():
        return err("Du har redan rapporterat det här – admin tittar på det.", 409)
    ep = str(b.get("episode") or "").strip()[:120]
    given = str(b.get("title") or "").strip()[:200]
    if movie:
        title = movie["title"] + (f" ({movie['year']})" if movie["year"] else "")
        if from_player and given and given != movie["title"] and not ep:
            ep = given                 # t.ex. avsnittet från spelaren
            if ep.startswith(movie["title"] + " – "):
                ep = ep[len(movie["title"]) + 3:]
    else:
        title = given or "Okänd titel"
    body = PROBLEMS[problem] + (f" · {ep}" if ep else "") + (f"\n{text}" if text else "")
    conn.execute("""INSERT INTO messages(user_id,username,category,body,created_at,movie_id,rating_key,title,problem,status)
                    VALUES(?,?,?,?,?,?,?,?,?,'open')""",
                 (u["id"], u["username"], "problem", body, int(time.time()), mid, rk, title, problem))
    conn.commit()
    log.info("Problem rapporterat av %s: %s (%s)", u["username"], title, problem)
    webpush.notify_admins_bg("⚑ Problem: " + title, f"{u['username']}: {PROBLEMS[problem]}" + (f" – {text[:80]}" if text else ""),
                             "/meddelanden", f"report-{mid or rk}")
    return ok({"ok": True})


@route("/api/local/messages/unread", methods=("GET",))
def local_messages_unread(request):
    """Antal nya: svar till användaren, och för admin olästa meddelanden."""
    u, e = require_user(request)
    if e:
        return e
    conn = db.connect()
    replies = conn.execute("SELECT COUNT(*) FROM messages WHERE user_id=? AND (reply IS NOT NULL OR (category='problem' AND COALESCE(status,'open')<>'open')) AND reply_seen=0",
                           (u["id"],)).fetchone()[0]
    inbox = conn.execute("SELECT COUNT(*) FROM messages WHERE read_at IS NULL").fetchone()[0] if u["is_admin"] else 0
    return ok({"replies": replies, "inbox": inbox})


@route("/api/local/admin/messages", methods=("GET",))
def admin_messages(request):
    u, e = _require_admin(request)
    if e:
        return e
    rows = db.connect().execute("SELECT * FROM messages ORDER BY (read_at IS NOT NULL), created_at DESC LIMIT 300").fetchall()
    return ok({"messages": [_msg_json(r, True) for r in rows], "categories": MSG_CATEGORIES})


@route("/api/local/admin/messages/{mid:int}", methods=("POST", "DELETE"))
def admin_message_update(request):
    """Admin: markera läst/oläst, svara, eller ta bort ett meddelande."""
    u, e = _require_admin(request)
    if e:
        return e
    mid = request.path_params["mid"]
    conn = db.connect()
    if not conn.execute("SELECT 1 FROM messages WHERE id=?", (mid,)).fetchone():
        return err("Meddelandet finns inte.", 404)
    if request.method == "DELETE":
        conn.execute("DELETE FROM messages WHERE id=?", (mid,))
    else:
        b = body_sync(request)
        if "read" in b:
            conn.execute("UPDATE messages SET read_at=? WHERE id=?", (int(time.time()) if b["read"] else None, mid))
        row = conn.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone()
        note = None
        if b.get("status") in REPORT_STATUS and row["category"] == "problem" and b["status"] != (row["status"] or "open"):
            conn.execute("UPDATE messages SET status=?, reply_seen=0, read_at=COALESCE(read_at, ?) WHERE id=?",
                         (b["status"], int(time.time()), mid))
            if b["status"] == "fixed":
                note = (f"✅ Åtgärdat: {row['title']}", "Problemet du rapporterade är fixat. Tack för att du sa till!")
            elif b["status"] == "wontfix":
                note = (f"{row['title']}", "Admin har tittat på problemet du rapporterade. Läs svaret under Kontakt.")
        if "reply" in b:
            rep = str(b.get("reply") or "").strip()[:2000]
            conn.execute("UPDATE messages SET reply=?, replied_at=?, reply_seen=0, read_at=COALESCE(read_at, ?) WHERE id=?",
                         (rep or None, int(time.time()) if rep else None, int(time.time()), mid))
            if rep and rep != (row["reply"] or ""):
                note = note or ("💬 Svar från Filmkväll", rep[:140])
        if note and row["user_id"] != u["id"]:
            webpush.notify_users_bg([row["user_id"]], note[0], note[1], "/kontakt", f"msg-{mid}")
    conn.commit()
    rows = conn.execute("SELECT * FROM messages ORDER BY (read_at IS NOT NULL), created_at DESC LIMIT 300").fetchall()
    return ok({"messages": [_msg_json(r, True) for r in rows]})


@route("/api/local/admin/import/search", methods=("GET",))
async def admin_import_search(request):
    """Admin: sök filmer/serier i TMDB för import (namn, TMDB-länk, TMDB-id eller IMDb-id)."""
    u, e = _require_admin(request)
    if e:
        return e
    if not tmdb_import.configured():
        return err("TMDB_TOKEN saknas i containern.", 400)
    res = await tmdb_import.admin_search(request.query_params.get("q", ""))
    conn = db.connect()
    out = []
    for r in res:
        media = r.get("media_type")
        lid = r["id"] + (db.TV_OFFSET if media == "tv" else 0)
        have = conn.execute("SELECT id FROM movies WHERE id=?", (lid,)).fetchone()
        date = r.get("release_date") or r.get("first_air_date") or ""
        out.append({"tmdb_id": r["id"], "media": media, "title": r.get("title") or r.get("name"),
                    "original_title": r.get("original_title") or r.get("original_name"), "year": date[:4] or None,
                    "poster": poster_url(r.get("poster_path")), "overview": (r.get("overview") or "")[:300],
                    "votes": r.get("vote_count") or 0, "local_id": lid if have else None})
    return ok({"results": out})


@route("/api/local/admin/import", methods=("POST",))
async def admin_import_title(request):
    """Admin: hämta (eller uppdatera) en film/serie från TMDB till databasen."""
    u, e = _require_admin(request)
    if e:
        return e
    b = await body_json(request)
    media = b.get("media")
    try:
        tid = int(b.get("tmdb_id"))
    except (TypeError, ValueError):
        return err("Ogiltigt id.", 400)
    if media not in ("movie", "tv"):
        return err("Ogiltig typ.", 400)
    lid = await bg.run_isolated(tmdb_import.admin_import, media, tid)
    if not lid:
        return err("Hittade inte titeln hos TMDB.", 404)
    log.info("Admin %s importerade %s %s", u["username"], media, tid)
    return ok({"local_id": lid})


@route("/api/local/admin/plex-matches", methods=("GET",))
async def admin_plex_matches(request):
    """Admin: senast tillagda titlar i Plex och vilken titel på sidan de är kopplade till."""
    u, e = _require_admin(request)
    if e:
        return e
    q = request.query_params
    typ = "show" if q.get("type") == "show" else "movie"
    only_bad = q.get("filter") == "unmatched"
    try:
        offset = max(0, int(q.get("offset") or 0))
    except ValueError:
        offset = 0

    def run():
        conn = db.connect()
        bad = "(i.tmdb_id IS NULL OR m.id IS NULL)"
        counts = conn.execute(f"""SELECT COUNT(*) total, SUM(CASE WHEN {bad} THEN 1 ELSE 0 END) unmatched
            FROM plex_items i LEFT JOIN movies m ON m.id=i.tmdb_id WHERE i.type=?""", (typ,)).fetchone()
        rows = conn.execute(f"""SELECT i.rating_key, i.title, i.year, i.thumb, i.added_at, i.tmdb_id, s.title library,
                m.id mid, m.title mtitle, m.original_title morig, m.year myear, m.poster_path,
                (SELECT 1 FROM plex_links l WHERE l.rating_key=i.rating_key) manual
            FROM plex_items i LEFT JOIN plex_sections s ON s.key=i.section_key LEFT JOIN movies m ON m.id=i.tmdb_id
            WHERE i.type=? {"AND " + bad if only_bad else ""}
            ORDER BY COALESCE(i.added_at,0) DESC LIMIT 61 OFFSET ?""", (typ, offset)).fetchall()
        norm = tmdb_import._norm_title
        out = []
        for r in rows[:60]:
            match = None
            if r["mid"]:
                warn = None
                if r["year"] and r["myear"] and abs(int(r["year"]) - int(r["myear"])) > 1:
                    warn = f"Året skiljer: {r['year']} i Plex, {r['myear']} på sidan"
                elif norm(r["title"]) not in (norm(r["mtitle"]), norm(r["morig"])):
                    warn = "Titeln skiljer sig från Plex"
                match = {"id": r["mid"], "title": r["mtitle"], "year": r["myear"], "poster": poster_url(r["poster_path"]),
                         "manual": bool(r["manual"]), "warn": warn}
            out.append({"rating_key": r["rating_key"], "title": r["title"], "year": r["year"], "library": r["library"],
                        "added_at": r["added_at"], "thumb": f"/api/local/plex/thumb/{r['rating_key']}" if r["thumb"] else None,
                        "match": match})
        return {"items": out, "more": len(rows) > 60, "total": counts["total"] or 0, "unmatched": counts["unmatched"] or 0,
                "last_sync": db.get_meta("plex_last_sync")}
    return ok(await bg.run_db(run))


@route("/api/local/admin/plex-matches/plex/{rk}", methods=("GET",))
async def admin_plex_match_plexinfo(request):
    """Admin: filminfo från Plex för en titel i Plex-matchning."""
    u, e = _require_admin(request)
    if e:
        return e
    rk = request.path_params["rk"]
    if not plex.valid_rk(rk):
        return err("Ogiltig titel.", 400)
    try:
        d = await plex.admin_item_info(rk)
    except ValueError as ex:
        return err(str(ex), 404)
    except Exception as ex:  # noqa: BLE001
        log.warning("Plex-info misslyckades: %s", ex)
        return err("Kunde inte nå Plex just nu.", 502)
    d["thumb"] = f"/api/local/plex/thumb/{rk}"
    d["source"] = "I Plex"
    return ok(d)


@route("/api/local/admin/plex-matches/tmdb/{media}/{tid:int}", methods=("GET",))
async def admin_plex_match_tmdbinfo(request):
    """Admin: filminfo från TMDB för ett förslag i Plex-matchning (hämtas inte in)."""
    u, e = _require_admin(request)
    if e:
        return e
    media = request.path_params["media"]
    tid = request.path_params["tid"]
    if media not in ("movie", "tv"):
        return err("Ogiltig typ.", 400)
    if not tmdb_import.configured():
        return err("TMDB_TOKEN saknas i containern.", 400)
    t = tmdb_import.Tmdb()
    try:
        d = await (tmdb_import.fetch_movie(t, tid) if media == "movie" else tmdb_import.fetch_tv(t, tid))
    finally:
        await t.close()
    if not d or not d.get("id"):
        return err("Hittade inte titeln hos TMDB.", 404)
    cr = d.get("credits") or d.get("aggregate_credits") or {}
    directors = [p["name"] for p in cr.get("crew", []) if p.get("job") == "Director"][:3] or \
        [p["name"] for p in d.get("created_by", [])][:3]
    date = d.get("release_date") or d.get("first_air_date") or ""
    lid = tid + (db.TV_OFFSET if media == "tv" else 0)
    have = db.connect().execute("SELECT 1 FROM movies WHERE id=?", (lid,)).fetchone()
    return ok({"source": "TMDB" + (" · finns på sidan" if have else ""),
               "title": d.get("title") or d.get("name"), "original_title": d.get("original_title") or d.get("original_name"),
               "year": date[:4] or None, "release_date": date or None, "summary": d.get("overview"), "tagline": d.get("tagline"),
               "runtime": d.get("runtime") or ((d.get("episode_run_time") or [None])[0]),
               "rating": round(d["vote_average"], 1) if d.get("vote_average") else None, "votes": d.get("vote_count"),
               "genres": [g["name"] for g in d.get("genres", [])][:6], "directors": directors,
               "cast": [p["name"] for p in cr.get("cast", [])[:6]],
               "countries": [c.get("name") for c in d.get("production_countries", [])][:3],
               "studio": ((d.get("production_companies") or [{}])[0]).get("name"),
               "seasons": d.get("number_of_seasons"), "episodes": d.get("number_of_episodes"),
               "imdb_id": d.get("imdb_id") or (d.get("external_ids") or {}).get("imdb_id"),
               "poster": poster_url(d.get("poster_path")), "tmdb_url": f"https://www.themoviedb.org/{media}/{tid}",
               "local_id": lid if have else None})


@route("/api/local/admin/plex-matches/link", methods=("POST",))
async def admin_plex_match_link(request):
    """Admin: koppla en Plex-titel till en titel från TMDB (hämtas in om den saknas). Gäller även efter synkar."""
    u, e = _require_admin(request)
    if e:
        return e
    b = await body_json(request)
    rk = str(b.get("rating_key") or "").strip()
    media = b.get("media")
    try:
        tid = int(b.get("tmdb_id"))
    except (TypeError, ValueError):
        return err("Ogiltigt id.", 400)
    if not plex.valid_rk(rk) or media not in ("movie", "tv"):
        return err("Välj en titel.", 400)
    lid = tid + (db.TV_OFFSET if media == "tv" else 0)
    if not db.connect().execute("SELECT 1 FROM movies WHERE id=?", (lid,)).fetchone():
        if not tmdb_import.configured():
            return err("TMDB_TOKEN saknas i containern.", 400)
        lid = await bg.run_isolated(tmdb_import.admin_import, media, tid)
        if not lid:
            return err("Hittade inte titeln hos TMDB.", 404)
    try:
        res = await plex.link_item(rk, lid, allow_cross=True)
    except ValueError as ex:
        return err(str(ex), 400)
    except Exception as ex:  # noqa: BLE001
        log.warning("Koppling till Plex misslyckades: %s", ex)
        return err("Kunde inte nå Plex just nu.", 502)
    # Samma film flera gånger i Plex (två servrar eller två filer): koppla även omatchade dubbletter
    also = 0
    conn = db.connect()
    src = conn.execute("SELECT type, title, year FROM plex_items WHERE rating_key=?", (rk,)).fetchone()
    if src:
        for d in conn.execute("""SELECT rating_key FROM plex_items i WHERE type=? AND title=? AND COALESCE(year,0)=COALESCE(?,0)
                AND rating_key != ? AND (tmdb_id IS NULL OR NOT EXISTS (SELECT 1 FROM movies m WHERE m.id=i.tmdb_id))""",
                              (src["type"], src["title"], src["year"], rk)).fetchall():
            try:
                await plex.link_item(d["rating_key"], lid, allow_cross=True)
                also += 1
            except Exception as ex:  # noqa: BLE001
                log.info("Dubblett %s kunde inte kopplas: %s", d["rating_key"], ex)
    log.info("%s matchade Plex-titel %s mot %s (+%d dubbletter)", u["username"], rk, lid, also)
    requests_view.invalidate()
    return ok({"local_id": lid, "also": also, "detail": f"{res['title']} är nu kopplad."})


# ------------------------------------------------------------------ Mina listor (egna listor)

def _ul_call(fn, *args):
    try:
        return ok(fn(*args) or {"ok": True})
    except userlists.ListError as ex:
        return err(str(ex), ex.status)


@route("/api/local/my-lists", methods=("GET", "POST"))
def my_lists(request):
    u, e = require_user(request)
    if e:
        return e
    if request.method == "GET":
        return ok(userlists.overview(u["id"]))
    if rate_limited(request, "my-lists", 60, 3600):
        return err("Du har skapat många listor på kort tid. Vänta en stund.", 429)
    b = body_sync(request)
    try:
        pid = userlists.create(u["id"], b.get("name"), b.get("description"), bool(b.get("shared")), b.get("movie_id"))
    except userlists.ListError as ex:
        return err(str(ex), ex.status)
    return ok({"id": pid, "list": userlists.detail(pid, u["id"])})


@route("/api/local/my-lists/for-movie/{mid:int}", methods=("GET",))
def my_lists_for_movie(request):
    u, e = require_user(request)
    if e:
        return e
    return ok({"lists": userlists.for_movie(u["id"], request.path_params["mid"])})


@route("/api/local/my-lists/{lid:int}", methods=("GET", "PATCH", "DELETE"))
def my_list_one(request):
    u, e = require_user(request)
    if e:
        return e
    lid = request.path_params["lid"]
    if request.method == "GET":
        return _ul_call(userlists.detail, lid, u["id"])
    if request.method == "DELETE":
        res = _ul_call(userlists.delete, lid, u["id"])
        if res.status_code == 200:
            job = plexcoll.forget("lista", lid)
            if job:
                bg.spawn(_safe(job))
        return res
    try:
        userlists.update(lid, u["id"], body_sync(request) or {})
    except userlists.ListError as ex:
        return err(str(ex), ex.status)
    return ok(userlists.detail(lid, u["id"]))


@route("/api/local/my-lists/{lid:int}/movies", methods=("POST",))
def my_list_add(request):
    u, e = require_user(request)
    if e:
        return e
    try:
        mid = int((body_sync(request) or {}).get("movie_id") or 0)
    except (TypeError, ValueError):
        mid = 0
    if not mid:
        return err("movie_id krävs.")
    return _ul_call(userlists.add, request.path_params["lid"], u["id"], mid)


@route("/api/local/my-lists/{lid:int}/movies/{mid:int}", methods=("DELETE",))
def my_list_remove(request):
    u, e = require_user(request)
    if e:
        return e
    return _ul_call(userlists.remove, request.path_params["lid"], u["id"], request.path_params["mid"])


# ------------------------------------------------------------------ import av betyg (IMDb, Letterboxd)

@route("/api/local/import-ratings", methods=("POST",))
async def import_ratings_start(request):
    u, e = require_user(request)
    if e:
        return e
    if int(request.headers.get("content-length") or 0) > rating_import.MAX_BYTES:
        return err("Filen är för stor (högst 15 MB).", 413)
    if rate_limited(request, "import-ratings", 10, 3600):
        return err("Du har importerat många gånger på kort tid. Vänta en stund.", 429)
    raw = await request.body()
    if len(raw) > rating_import.MAX_BYTES:
        return err("Filen är för stor (högst 15 MB).", 413)
    if not raw:
        return err("Välj en fil.")
    qp = request.query_params
    try:
        token = await asyncio.to_thread(rating_import.start, u["id"], raw, qp.get("source") or "", (qp.get("name") or "")[:200])
    except rating_import.RatingImportError as ex:
        return err(str(ex))
    return ok({"job": token})


@route("/api/local/import-ratings/{job}", methods=("GET",))
def import_ratings_status(request):
    u, e = require_user(request)
    if e:
        return e
    try:
        return ok(rating_import.status(request.path_params["job"], u["id"]))
    except rating_import.RatingImportError as ex:
        return err(str(ex), 404)


@route("/api/local/import-ratings/{job}/apply", methods=("POST",))
def import_ratings_apply(request):
    u, e = require_user(request)
    if e:
        return e
    try:
        return ok(rating_import.apply(request.path_params["job"], u["id"], body_sync(request) or {}))
    except rating_import.RatingImportError as ex:
        return err(str(ex))


# ------------------------------------------------------------------ importera lista (IMDb, Letterboxd)

@route("/api/local/import-list", methods=("POST",))
async def import_list_start(request):
    """Länk i JSON ({"url": …}) eller IMDb:s CSV-export som filinnehåll (?name=filnamn)."""
    u, e = require_user(request)
    if e:
        return e
    if int(request.headers.get("content-length") or 0) > rating_import.MAX_BYTES:
        return err("Filen är för stor (högst 15 MB).", 413)
    if rate_limited(request, "import-list", 15, 3600):
        return err("Du har importerat många listor på kort tid. Vänta en stund.", 429)
    raw = await request.body()
    ctype = request.headers.get("content-type") or ""
    try:
        if "json" in ctype:
            try:
                b = json.loads(raw or b"{}")
            except ValueError:
                b = {}
            token = await asyncio.to_thread(list_import.start, u["id"], (b.get("url") if isinstance(b, dict) else "") or "")
        else:
            if not raw:
                return err("Välj en fil.")
            token = await asyncio.to_thread(list_import.start, u["id"], None, raw, (request.query_params.get("name") or "")[:200])
    except list_import.ListImportError as ex:
        return err(str(ex))
    return ok({"job": token})


@route("/api/local/import-list/{job}", methods=("GET",))
def import_list_status(request):
    u, e = require_user(request)
    if e:
        return e
    try:
        return ok(list_import.status(request.path_params["job"], u["id"]))
    except list_import.ListImportError as ex:
        return err(str(ex), 404)


@route("/api/local/import-list/{job}/apply", methods=("POST",))
def import_list_apply(request):
    u, e = require_user(request)
    if e:
        return e
    try:
        return ok(list_import.apply(request.path_params["job"], u["id"], body_sync(request) or {}))
    except (list_import.ListImportError, userlists.ListError) as ex:
        return err(str(ex))


# ------------------------------------------------------------------ filmserier, maraton, jämför, topplistor

def _int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


@route("/api/local/franchises", methods=("GET",))
def franchises_index(request):
    u, e = require_user(request)
    if e:
        return e
    qp = request.query_params
    return ok(explore.franchises((qp.get("q") or "").strip()[:100], qp.get("sort") or "popularity",
                                 max(0, _int(qp.get("offset"))), qp.get("plex") == "1"))


@route("/api/local/franchises/{cid:int}", methods=("GET",))
async def franchise_get(request):
    u, e = require_user(request)
    if e:
        return e
    cid = request.path_params["cid"]
    try:
        await asyncio.wait_for(asyncio.shield(bg.run_isolated(explore.refresh_collection, cid)), timeout=12)
    except asyncio.TimeoutError:
        log.info("Filmserie %s: TMDB tog för lång tid, visar det som finns", cid)
    d = await bg.run_db(explore.franchise, cid, u["id"])
    if not d:
        return err("Filmserien finns inte.", 404)
    return ok(d)


@route("/api/local/franchises/{cid:int}/save-list", methods=("POST",))
def franchise_save_list(request):
    u, e = require_user(request)
    if e:
        return e
    try:
        pid = explore.save_as_list(request.path_params["cid"], u["id"], bool((body_sync(request) or {}).get("shared")))
    except userlists.ListError as ex:
        return err(str(ex), ex.status)
    return ok({"id": pid})


@route("/api/local/marathon/{kind}/{ident:int}", methods=("GET",))
def marathon_get(request):
    u, e = require_user(request)
    if e:
        return e
    d = explore.marathon(request.path_params["kind"], request.path_params["ident"], u["id"])
    if not d:
        return err("Hittade inget att planera.", 404)
    return ok(d)


@route("/api/local/compare", methods=("GET",))
def compare_get(request):
    u, e = require_user(request)
    if e:
        return e
    qp = request.query_params
    a, b = _int(qp.get("a")), _int(qp.get("b"))
    if not a:
        return err("Välj en titel.")
    d = explore.compare(a, b or None, u["id"])
    if not d["a"]:
        return err("Titeln finns inte.", 404)
    return ok(d)


@route("/api/local/toplists", methods=("GET",))
def toplists_get(request):
    u, e = require_user(request)
    if e:
        return e
    qp = request.query_params
    kind = qp.get("kind") or explore.TOPLISTS[0][0]
    rows = explore.toplist(kind, qp.get("plex") == "1")
    if rows is None:
        return err("Okänd topplista.", 404)
    return ok({"kind": kind, "lists": [{"key": k, "label": l, "info": i} for k, l, i in explore.TOPLISTS], "rows": rows})


@route("/api/local/plex-collection/{source}/{sid}", methods=("GET", "POST", "DELETE"))
async def plex_collection(request):
    """Skicka en egen lista, en filmserie (maratonplan) eller ett gemensamt filmval till Plex som samling."""
    u, e = require_user(request)
    if e:
        return e
    source, sid = request.path_params["source"], request.path_params["sid"]
    if source not in plexcoll.SOURCES or not re.fullmatch(r"[A-Za-z0-9]{1,24}", sid):
        return err("Finns inte.", 404)
    try:
        if request.method == "GET":
            if not plexcoll.can_use(u):
                return ok({"allowed": False})
            await bg.run_db(plexcoll._source, source, sid, u)
            return ok({"allowed": True, **plexcoll.status(source, sid)})
        if rate_limited(request, "plex-coll", 20, 600):
            return err("För många försök. Vänta en stund.", 429)
        if request.method == "DELETE":
            return ok({"allowed": True, **await plexcoll.remove(source, sid, u)})
        return ok({"allowed": True, **await asyncio.wait_for(plexcoll.send(source, sid, u), 120)})
    except plexcoll.CollError as ex:
        return err(str(ex), ex.status)
    except (httpx.HTTPError, asyncio.TimeoutError, KeyError, ValueError) as ex:
        log.warning("Plex-samling %s/%s misslyckades: %r", source, sid, ex)
        return err("Plex svarade inte som väntat. Försök igen om en stund.", 502)


# ------------------------------------------------------------------ omgång 3

def _call(fn, *args, errs=(riddle.RiddleError, prefs.PrefError, ValueError)):
    try:
        return ok(fn(*args))
    except errs as ex:
        return err(str(ex), getattr(ex, "status", 400))


@route("/api/local/riddle", methods=("GET",))
def riddle_get(request):
    u, e = require_user(request)
    if e:
        return e
    return _call(riddle.state, u["id"])


@route("/api/local/riddle/guess", methods=("POST",))
def riddle_guess(request):
    u, e = require_user(request)
    if e:
        return e
    if rate_limited(request, "riddle", 60, 600):
        return err("För många gissningar. Vänta en stund.", 429)
    return _call(riddle.guess, u["id"], (body_sync(request) or {}).get("movie_id"))


@route("/api/local/riddle/give-up", methods=("POST",))
def riddle_give_up(request):
    u, e = require_user(request)
    if e:
        return e
    return _call(riddle.give_up, u["id"])


@route("/api/local/riddle/leaderboard", methods=("GET",))
def riddle_board(request):
    u, e = require_user(request)
    if e:
        return e
    m = request.query_params.get("month") or None
    if m and not re.fullmatch(r"\d{4}-\d{2}", m):
        m = None
    return ok(riddle.leaderboard(u["id"], m))


@route("/api/local/recent", methods=("GET", "POST", "DELETE"))
def recent_views(request):
    u, e = require_user(request)
    if e:
        return e
    if request.method == "GET":
        return ok({"items": prefs.recent_get(u["id"])})
    if request.method == "DELETE":
        return ok({"items": prefs.recent_clear(u["id"])})
    return _call(lambda: {"items": prefs.recent_merge(u["id"], (body_sync(request) or {}).get("items"))})


@route("/api/v1/me/saved-filters/", methods=("GET", "POST"))
def saved_filters(request):
    """Filterpanelens Sparade/Spara (originalets API)."""
    u, e = require_user(request)
    if e:
        return e
    if request.method == "GET":
        return ok(prefs.filters_list(u["id"]))
    b = body_sync(request) or {}
    return _call(prefs.filter_create, u["id"], b.get("name"), b.get("filters"))


@route("/api/v1/me/saved-filters/{fid:int}", methods=("PUT", "PATCH", "DELETE"))
def saved_filter_one(request):
    u, e = require_user(request)
    if e:
        return e
    fid = request.path_params["fid"]
    if request.method == "DELETE":
        return _call(lambda: (prefs.filter_delete(fid, u["id"]), {"ok": True})[1])
    return _call(prefs.filter_update, fid, u["id"], body_sync(request) or {})


@route("/api/local/taste-test", methods=("GET", "POST"))
def taste_test(request):
    u, e = require_user(request)
    if e:
        return e
    if request.method == "GET":
        return ok(taste.test_cards(u["id"]))
    b = body_sync(request) or {}
    return _call(taste.answer, u["id"], b.get("movie_id"), b.get("answer"))


@route("/api/local/taste-poster", methods=("GET",))
def taste_poster(request):
    u, e = require_user(request)
    if e:
        return e
    q = request.query_params
    ids = [x for x in (q.get("ids") or "").split(",") if x.isdigit()]
    return _call(taste.poster_data, u["id"], q.get("source") or "top", q.get("list") if (q.get("list") or "").isdigit() else None,
                 ids, _int(q.get("count"), 9))


_IMG_CACHE = {}


@route("/api/local/tmdb-img/{size}/{file}", methods=("GET",))
async def tmdb_img(request):
    """TMDB-affischer via servern, så att smakpostern kan ritas och sparas som bild i webbläsaren."""
    u, e = require_user(request)
    if e:
        return e
    size, file = request.path_params["size"], request.path_params["file"]
    if size not in ("w185", "w342", "w500") or not re.fullmatch(r"[A-Za-z0-9_-]{5,64}\.(jpg|png)", file):
        return err("Finns inte.", 404)
    key = size + "/" + file
    data = _IMG_CACHE.get(key)
    if data is None:
        try:
            async with httpx.AsyncClient(timeout=15) as c:
                r = await c.get("https://image.tmdb.org/t/p/" + key)
            if r.status_code != 200 or len(r.content) > 3_000_000:
                return err("Bilden kunde inte hämtas.", 404)
            data = r.content
        except httpx.HTTPError:
            return err("Bilden kunde inte hämtas.", 502)
        if len(_IMG_CACHE) > 300:
            _IMG_CACHE.pop(next(iter(_IMG_CACHE)))
        _IMG_CACHE[key] = data
    return Response(data, media_type="image/png" if file.endswith(".png") else "image/jpeg",
                    headers={"Cache-Control": "private, max-age=86400"})


MOBILE_THEMES = ("A", "B")


def _mobile_theme():
    t = (db.get_meta("mobile_theme") or "A").upper()
    return t if t in MOBILE_THEMES else "A"


@route("/api/local/admin/settings/mobile-theme", methods=("GET", "PUT"))
def admin_mobile_theme(request):
    """Mobilmenyns tema (A = snabbval under sidhuvudet, B = snabbval i profilmenyn), gäller alla."""
    u, e = _require_admin(request)
    if e:
        return e
    if request.method == "PUT":
        t = str((body_sync(request)).get("theme") or "").upper()
        if t not in MOBILE_THEMES:
            return err("Okänt tema.", 400)
        db.set_meta("mobile_theme", t)
    return ok({"theme": _mobile_theme()})


@route("/api/local/admin/settings/requests-theme", methods=("GET", "PUT"))
def admin_requests_theme(request):
    """Tema för Requests-sidan (A–D), gäller alla. Bara admin kan byta."""
    u, e = _require_admin(request)
    if e:
        return e
    if request.method == "PUT":
        t = str((body_sync(request)).get("theme") or "").upper()
        if t not in requests_view.THEMES:
            return err("Okänt tema.", 400)
        db.set_meta("requests_theme", t)
        requests_view.invalidate()
    return ok({"theme": requests_view.theme()})


@route("/api/local/requests/item/{key}", methods=("DELETE",))
async def local_request_delete_item(request):
    """Ta bort en önskan: användare sina egna, administratören vilken som helst."""
    u, e = require_user(request)
    if e:
        return e
    try:
        good, text = await _delete_request(u, request.path_params["key"])
    except httpx.HTTPError as ex:
        good, text = False, f"Kunde inte nå tjänsten: {ex}"
    if good:
        db.connect().execute("DELETE FROM request_shares WHERE item_key=?", (request.path_params["key"],))
        db.connect().commit()
    requests_view.invalidate()
    return ok({"ok": True, "detail": text}) if good else err(text, 400)


@route("/api/local/requests/{rid:int}", methods=("DELETE",))
async def local_request_delete(request):
    u, e = require_user(request)
    if e:
        return e
    good, text = await _delete_request(u, f"local-{request.path_params['rid']}")
    requests_view.invalidate()
    return ok({"ok": True, "detail": text}) if good else err(text, 400)


def _user_section_keys(u):
    conn = db.connect()
    if u["is_admin"]:
        return [r[0] for r in conn.execute("SELECT key FROM plex_sections")]
    if accounts.site_perms(u):      # e-postkonto, eller Plex-konto med egna behörigheter på sidan
        return accounts.section_keys(u, [r[0] for r in conn.execute("SELECT key FROM plex_sections")])
    return [r[0] for r in conn.execute("SELECT section_key FROM user_sections WHERE user_id=?", (u["id"],))]


def _visible_section_keys(u, keys=None):
    """Biblioteken som visas för personen. Båda Plex-servrarna har samma filmer: ett bibliotek på den andra
    servern döljs om personen redan ser ett med samma namn och sort på huvudservern (titlarna i det används
    ändå vid uppspelning). Annars syns inte att det finns två servrar."""
    keys = list(_user_section_keys(u) if keys is None else keys)
    if not any(str(k).startswith("s2:") for k in keys):
        return keys
    rows = {r["key"]: (str(r["title"] or "").strip().lower(), r["type"])
            for r in db.connect().execute("SELECT key, title, type FROM plex_sections")}
    main_ = {rows[k] for k in keys if not str(k).startswith("s2:") and k in rows}
    return [k for k in keys if not (str(k).startswith("s2:") and rows.get(k) in main_)]


def _borrowed(u, section_key):
    """Plex-konto (admin eller med egna behörigheter) som öppnar ett bibliotek som inte delats med det i Plex: då används
    serverns token och tittarhistoriken sparas på sidan (som för e-postkonton)."""
    return (not accounts.is_local(u) and not u["plex_owner"] and (u["is_admin"] or accounts.site_perms(u))
            and str(section_key) not in accounts.plex_shared(u["id"]))


@route("/api/local/plex/sections", methods=("GET",))
async def local_plex_sections(request):
    u, e = require_user(request)
    if e:
        return e
    keys = _visible_section_keys(u)
    if not keys and not u["is_admin"] and not accounts.is_local(u):
        # Biblioteksbehörighet har inte synkats än för den här användaren
        asyncio.create_task(_safe(plex.sync_watched(u["id"])))
    rows = db.connect().execute("SELECT * FROM plex_sections ORDER BY rowid").fetchall()
    return ok([{"key": r["key"], "title": r["title"], "type": r["type"], "count": r["item_count"]}
               for r in rows if r["key"] in keys])


@route("/api/local/plex/new", methods=("GET",))
def local_plex_new(request):
    """Antal titlar som lagts till i användarens bibliotek sedan 'since' (unix-tid), för "Senaste" i Plex-menyn."""
    u, e = require_user(request)
    if e:
        return e
    try:
        since = int(request.query_params.get("since") or 0)
    except ValueError:
        since = 0
    if since <= 0:
        since = int(time.time()) - 7 * 86400
    keys = _visible_section_keys(u)
    if not keys:
        return ok({"count": 0, "since": since})
    n = db.connect().execute("SELECT COUNT(*) FROM plex_items WHERE added_at > ? AND section_key IN (%s)"
                             % ",".join("?" * len(keys)), [since, *keys]).fetchone()[0]
    return ok({"count": n, "since": since})


@route("/api/local/plex/sections/{key}/items", methods=("GET",))
def local_plex_items(request):
    u, e = require_user(request)
    if e:
        return e
    key = request.path_params["key"]
    if key not in _user_section_keys(u):
        return err("Du har inte tillgång till det här biblioteket.", 403)
    conn = db.connect()
    sec = conn.execute("SELECT * FROM plex_sections WHERE key=?", (key,)).fetchone()
    if not sec:
        return err("Biblioteket finns inte.", 404)
    rows = conn.execute("""SELECT i.*, m.poster_path, m.vote_average, m.genres, m.id AS movie_id FROM plex_items i
        LEFT JOIN movies m ON m.id=i.tmdb_id
        WHERE i.section_key=? ORDER BY i.title COLLATE NOCASE""", (key,)).fetchall()
    watched = {r[0] for r in conn.execute("SELECT movie_id FROM watched WHERE user_id=?", (u["id"],))}
    progress = {r["rating_key"]: (r["viewed"], r["total"]) for r in conn.execute(
        "SELECT rating_key, viewed, total FROM user_plex_watched WHERE user_id=?", (u["id"],))}
    items = []
    for r in rows:
        in_db = r["movie_id"] is not None
        items.append({
            "rating_key": r["rating_key"],
            "title": r["title"],
            "year": r["year"],
            "type": r["type"],
            "added_at": r["added_at"],
            "seasons": r["seasons"],
            "episodes": r["episodes"],
            "rating": round(r["vote_average"], 1) if r["vote_average"] else None,
            "poster_url": poster_url(r["poster_path"], "w342") if r["poster_path"]
            else (f"/api/local/plex/thumb/{r['rating_key']}" if r["thumb"] else None),
            "url": f"/movies/{r['movie_id']}" if in_db else config.plex_web_url(r["rating_key"]),
            "external": not in_db,
            "plex_url": config.plex_web_url(r["rating_key"]),
            "watched": bool((in_db and r["movie_id"] in watched)
                            or (r["rating_key"] in progress and progress[r["rating_key"]][0] >= (progress[r["rating_key"]][1] or 1))),
            "viewed_episodes": progress.get(r["rating_key"], (None, None))[0] if r["type"] == "show" else None,
            "genres": _jl(r["genres"]),
        })
    return ok({"key": sec["key"], "title": sec["title"], "type": sec["type"], "items": items})


def _fmt_ms(ms):
    if not ms:
        return None
    m = int(ms) // 60000
    h, m = divmod(m, 60)
    return f"{h}h {m}m" if h else f"{m}m"


@route("/api/local/plex/have", methods=("GET",))
def local_plex_have(request):
    """Id:n på allt som finns i Plex – för Plex-märket på affischerna i översikterna."""
    u, e = require_user(request)
    if e:
        return e
    from .serializers import UserState
    return ok({"ids": [i for i in UserState(u["id"]).plex if i is not None]})


@route("/api/local/plex/items/{rk}", methods=("GET",))
async def local_plex_item(request):
    u, e = require_user(request)
    if e:
        return e
    rk = request.path_params["rk"]
    conn = db.connect()
    keys = _user_section_keys(u)
    row = conn.execute("SELECT * FROM plex_items WHERE rating_key=? AND section_key IN (%s) LIMIT 1"
                       % ",".join("?" * max(1, len(keys))), (rk, *(keys or [""]))).fetchone()
    user_token = plex.tokens_for(u["id"])          # {serverprefix: token}
    # Plex-konto med bibliotek på sidan som inte delats i Plex: serverns token och egen historik på sidan
    may_borrow = not accounts.is_local(u) and not u["plex_owner"] and (u["is_admin"] or accounts.site_perms(u))
    borrowed = _borrowed(u, row["section_key"]) if row else None
    token = plex.ADMIN if borrowed or (borrowed is None and may_borrow) else user_token
    try:
        # Hämtas med användarens egen token – Plex nekar titlar personen inte har tillgång till
        meta, seasons = await plex.item_details(rk, token)
        if borrowed is None and may_borrow:
            sec = accounts.section_of(meta)
            if not u["is_admin"] and sec not in keys:
                return err("Du har inte tillgång till den här titeln.", 403)
            borrowed = _borrowed(u, sec)
            if not borrowed and token != user_token:
                meta, seasons = await plex.item_details(rk, user_token)
    except plex.PlexError as ex:
        return err(str(ex), 404)
    except Exception as ex:  # noqa: BLE001
        log.warning("Plex-detaljer %s: %s", rk, ex)
        return err("Kunde inte hämta uppgifter från Plex.", 502)
    local_user = accounts.is_local(u) or bool(borrowed)
    if local_user:   # e-postkonto (eller lånat bibliotek): egen tittarhistorik i stället för serverkontots i Plex
        meta.pop("lastViewedAt", None)
        accounts.overlay(u["id"], meta)
        for sn in seasons:
            accounts.overlay(u["id"], sn)
    if not row:
        # Nytillagd i Plex (efter senaste bibliotekssynken): koppla till TMDB direkt
        sec = str(meta.get("librarySectionID") or "")
        if accounts.site_perms(u) and not u["is_admin"]:
            sec = accounts.section_of(meta)
            if sec not in keys:
                return err("Du har inte tillgång till den här titeln.", 403)
        elif keys and sec and sec not in keys and not u["is_admin"]:
            return err("Du har inte tillgång till den här titeln.", 403)
        try:
            lid = await plex.local_id_for(meta)
        except Exception as ex:  # noqa: BLE001
            log.info("TMDB-koppling för %s misslyckades: %s", rk, ex)
            lid = None
        row = {"tmdb_id": lid, "thumb": meta.get("thumb"), "art": meta.get("art")}

    movie = conn.execute("SELECT * FROM movies WHERE id=?", (row["tmdb_id"],)).fetchone() if row["tmdb_id"] else None
    raw_tmdb = row["tmdb_id"] - db.TV_OFFSET if row["tmdb_id"] and row["tmdb_id"] > db.TV_OFFSET else row["tmdb_id"]
    rating_info = await ratings.collect(meta, raw_tmdb, movie)

    def tags(key, limit=None):
        return [t.get("tag") for t in (meta.get(key) or [])[:limit] if t.get("tag")]

    media = (meta.get("Media") or [{}])[0]
    is_show = meta.get("type") == "show"
    viewed = meta.get("viewedLeafCount") if is_show else None
    total = meta.get("leafCount") if is_show else None
    data = {
        "rating_key": rk,
        "type": meta.get("type"),
        "title": meta.get("title"),
        "original_title": meta.get("originalTitle"),
        "year": meta.get("year"),
        "tagline": meta.get("tagline"),
        "summary": meta.get("summary") or (movie["overview"] if movie else None),
        "genres": tags("Genre") or (db.jl(movie["genres"]) if movie else []),
        "directors": tags("Director"),
        "writers": tags("Writer", 4),
        "studio": meta.get("studio"),
        "content_rating": meta.get("contentRating"),
        "released": meta.get("originallyAvailableAt"),
        "duration": _fmt_ms(meta.get("duration")) if not is_show else None,
        "cast": [{"name": r.get("tag"), "role": r.get("role"), "photo": r.get("thumb")}
                 for r in (meta.get("Role") or [])[:12]],
        "ratings": rating_info,
        "poster_url": poster_url(movie["poster_path"], "w500") if movie and movie["poster_path"]
        else (f"/api/local/plex/img?path={row['thumb']}" if row["thumb"] else None),
        "backdrop_url": poster_url(movie["backdrop_path"], "w1280") if movie and movie["backdrop_path"]
        else (f"/api/local/plex/img?path={row['art']}" if row["art"] else None),
        "plex_url": None if local_user else config.plex_web_url(rk),
        "film_url": f"/movies/{movie['id']}" if movie else None,
        "watched": (viewed is not None and total and viewed >= total) or (not is_show and (meta.get("viewCount") or 0) > 0),
        "in_progress": bool(meta.get("viewOffset")) and not is_show,
        "progress_pct": round(100 * meta["viewOffset"] / meta["duration"]) if meta.get("viewOffset") and meta.get("duration") else None,
        "view_count": meta.get("viewCount"),
        "last_viewed": meta.get("lastViewedAt"),
        "episodes": total,
        "viewed_episodes": viewed,
        "seasons": [{"title": sn.get("title"), "episodes": sn.get("leafCount"), "viewed": sn.get("viewedLeafCount") or 0}
                    for sn in seasons if sn.get("type") == "season"],
        "video": " · ".join(x for x in [
            (str(media.get("videoResolution")).upper() + ("p" if str(media.get("videoResolution", "")).isdigit() else ""))
            if media.get("videoResolution") else None,
            str(media.get("videoCodec") or "").upper() or None,
            (str(media.get("audioCodec") or "").upper() + (f" {media.get('audioChannels')}ch" if media.get("audioChannels") else ""))
            if media.get("audioCodec") else None,
        ] if x) or None,
    }
    return ok(data)


_latest_cache = {}
_IMG_PATH = re.compile(r"^(s2:)?/library/metadata/\d+/(thumb|art)(/\d+)?$")


LATEST_GROUPS = {   # menyval under Senaste som visar det senaste i vissa bibliotek (matchas på namn)
    "svenska-filmer": {"title": "Svenska filmer", "type": "movie", "match": r"svensk|swedish"},
    "barnfilmer": {"title": "Barnfilmer", "type": "movie", "match": r"barn|kids|children"},
    "barnserier": {"title": "Barnserier", "type": "show", "match": r"barn|kids|children"},
    "svenska-serier": {"title": "Svenska serier", "type": "show", "match": r"svensk|swedish"},
}


@route("/api/local/plex/latest", methods=("GET",))
async def local_plex_latest(request):
    """Senaste filmer (från innevarande år) eller senaste avsnitt från Plex, 30 st.
    group=svenska-filmer/barnfilmer/barnserier: det senaste i bibliotek vars namn matchar (oavsett år)."""
    u, e = require_user(request)
    if e:
        return e
    group = LATEST_GROUPS.get(request.query_params.get("group") or "")
    keys = set(_visible_section_keys(u))
    if group:
        kind = "episodes" if group["type"] == "show" else "movies"
        year = None
        rows = db.connect().execute("SELECT key, title, type FROM plex_sections").fetchall()
        keys = {r["key"] for r in rows if r["key"] in keys and r["type"] == group["type"]
                and re.search(group["match"], r["title"] or "", re.I)}
    else:
        kind = "episodes" if request.query_params.get("kind") in ("episodes", "serier", "shows") else "movies"
        year = int(request.query_params.get("year") or time.localtime().tm_year)
    key = (u["id"], kind, year, request.query_params.get("group") if group else None)
    hit = _latest_cache.get(key)
    if hit and time.time() - hit[0] < 120 and request.query_params.get("refresh") != "1":
        return ok(hit[1])
    conn = db.connect()
    token = plex.tokens_for(u["id"])
    lent = {k for k in keys if _borrowed(u, k)}      # bibliotek på sidan som inte delats i Plex
    try:
        yr = year if kind == "movies" else None
        items = await plex.latest(token, keys - lent, kind, 30, yr) if keys - lent else []
        if lent:
            extra = await plex.latest(plex.ADMIN, lent, kind, 30, yr)
            for it in extra:
                it["_lent"] = True
            items = sorted(items + extra, key=lambda i: i.get("addedAt") or 0, reverse=True)[:30]
    except Exception as ex:  # noqa: BLE001
        log.warning("Senaste från Plex: %s", ex)
        return err("Kunde inte hämta från Plex.", 502)
    local = {r["rating_key"]: r["tmdb_id"] for r in conn.execute("SELECT rating_key, tmdb_id FROM plex_items")}
    local_user = accounts.is_local(u)
    out = []
    for it in items:
        rk = str(it.get("ratingKey"))
        if local_user or it.pop("_lent", False):
            accounts.overlay(u["id"], it)
        if kind == "movies":
            lid = local.get(rk)
            out.append({"rating_key": rk, "type": "movie", "title": it.get("title"), "year": it.get("year"),
                        "added_at": it.get("addedAt"), "section": it.get("_section"),
                        "poster_url": f"/api/local/plex/img?path={it['thumb']}" if it.get("thumb") else None,
                        "watched": (it.get("viewCount") or 0) > 0, "url": f"/movies/{lid}" if lid else None,
                        "plex_url": None if local_user else config.plex_web_url(rk)})
        else:
            show_rk = str(it.get("grandparentRatingKey") or "")
            s_no, e_no = it.get("parentIndex"), it.get("index")
            code = f"S{int(s_no):02d}E{int(e_no):02d}" if s_no is not None and e_no is not None else ""
            poster = it.get("grandparentThumb") or it.get("parentThumb") or it.get("thumb")
            out.append({"rating_key": rk, "show_rating_key": show_rk, "type": "episode",
                        "title": it.get("grandparentTitle") or it.get("title"), "episode_title": it.get("title"),
                        "episode_code": code, "year": it.get("year"), "added_at": it.get("addedAt"),
                        "aired": it.get("originallyAvailableAt"), "section": it.get("_section"),
                        "poster_url": f"/api/local/plex/img?path={poster}" if poster else None,
                        "watched": (it.get("viewCount") or 0) > 0,
                        "plex_url": None if local_user else config.plex_web_url(rk)})
    data = {"kind": kind, "year": year if kind == "movies" else None, "items": out,
            "group": group["title"] if group else None, "has_library": bool(keys)}
    _latest_cache[key] = (time.time(), data)
    return ok(data)


# ---------- Plex-bibliotekens undersidor: Senaste (rader som i Plex) och Genre ----------

_home_cache = {}

# Säsongslistor: (månader, rubrik, nyckelord, genrer). Första som matchar dagens datum och har titlar används.
SEASONAL = [
    (lambda m, d: m == 12 or (m == 11 and d >= 15) or (m == 1 and d <= 6), "Tomtens snälla lista 🎄",
     {"christmas", "santa claus", "christmas party", "christmas eve", "christmas tree", "north pole", "elves", "holiday",
      "christmas music", "winter holiday", "advent"}, set(), re.compile(r"\b(jul|christmas|xmas|santa|tomte)", re.I)),
    (lambda m, d: m == 10 or (m == 11 and d <= 2), "Halloween 🎃",
     {"halloween", "haunted house", "ghost", "witch", "zombie", "vampire"}, {"Horror"}, re.compile(r"halloween", re.I)),
    (lambda m, d: m == 2, "Alla hjärtans dag ❤️", {"valentine's day", "romantic comedy", "love"}, {"Romance"}, None),
    (lambda m, d: m in (6, 7, 8), "Sommarfilmer ☀️",
     {"summer", "summer vacation", "beach", "summer camp", "road trip", "midsummer"}, set(), re.compile(r"sommar|summer", re.I)),
    (lambda m, d: m in (3, 4), "Påsk och vår 🐣", {"easter", "spring", "easter bunny"}, set(), re.compile(r"påsk|easter", re.I)),
]


def _jl(v):
    try:
        return json.loads(v) if v else []
    except ValueError:
        return []


def _row_item(it, conn_local, local_user, borrowed, uid, kind):
    """Plex-post -> kort på sidan (film, serie eller avsnitt)."""
    if local_user or borrowed:
        accounts.overlay(uid, it)
    rk = str(it.get("ratingKey"))
    typ = it.get("type")
    dur, off = it.get("duration") or 0, it.get("viewOffset") or 0
    pct = round(off * 100 / dur) if dur and off else None
    if typ == "episode":
        s_no, e_no = it.get("parentIndex"), it.get("index")
        code = f"S{int(s_no):02d}E{int(e_no):02d}" if s_no is not None and e_no is not None else ""
        poster = it.get("grandparentThumb") or it.get("parentThumb") or it.get("thumb")
        show = conn_local.get(str(it.get("grandparentRatingKey") or ""), (None, None))
        return {"rating_key": rk, "open_key": str(it.get("grandparentRatingKey") or rk), "type": "episode",
                "title": it.get("grandparentTitle") or it.get("title"),
                "sub": " · ".join(x for x in (code, it.get("title")) if x), "year": it.get("year"),
                "poster_url": poster_url(show[1], "w342") if show[1] else
                (f"/api/local/plex/img?path={poster}" if poster else None),
                "watched": (it.get("viewCount") or 0) > 0, "progress": pct,
                "left_min": round((dur - off) / 60000) if pct else None,
                "added_at": it.get("addedAt"), "released": it.get("originallyAvailableAt")}
    lid, ppath = conn_local.get(rk, (None, None))
    out = {"rating_key": rk, "open_key": rk, "type": typ, "title": it.get("title"), "year": it.get("year"),
           "sub": str(it.get("year") or ""),
           "poster_url": poster_url(ppath, "w342") if ppath else
           (f"/api/local/plex/img?path={it['thumb']}" if it.get("thumb") else None),
           "watched": (it.get("viewCount") or 0) > 0 if typ == "movie" else
           bool(it.get("leafCount")) and (it.get("viewedLeafCount") or 0) >= (it.get("leafCount") or 0),
           "progress": pct, "left_min": round((dur - off) / 60000) if pct else None,
           "added_at": it.get("addedAt"), "released": it.get("originallyAvailableAt"),
           "url": f"/movies/{lid}" if lid else None}
    if typ == "show" and it.get("leafCount"):
        out["sub"] = " · ".join(x for x in (str(it.get("year") or ""),
                                              f"{it.get('viewedLeafCount') or 0}/{it['leafCount']} avsnitt sedda") if x)
    return out


def _dedupe_shows(items, limit):
    seen, out = set(), []
    for i in items:
        k = i.get("open_key") if i["type"] == "episode" else i["rating_key"]
        if k in seen:
            continue
        seen.add(k)
        out.append(i)
    return out[:limit]


def _local_continue(u, key, conn):
    """Fortsätt titta från sidans egen tittarhistorik (e-postkonton och lånade bibliotek)."""
    rows = conn.execute("""SELECT p.*, i.title, i.thumb, i.year, i.type, i.rating_key AS item_rk, m.poster_path
        FROM user_progress p JOIN plex_items i ON i.section_key=? AND i.rating_key=COALESCE(p.show_key, p.rating_key)
        LEFT JOIN movies m ON m.id=i.tmdb_id
        WHERE p.user_id=? AND p.watched=0 AND p.offset_ms>0 ORDER BY p.updated_at DESC LIMIT 40""",
                        (key, u["id"])).fetchall()
    out = []
    for r in rows:
        pct = round(r["offset_ms"] * 100 / r["duration"]) if r["duration"] else None
        out.append({"rating_key": r["rating_key"], "open_key": r["item_rk"], "type": "episode" if r["show_key"] else r["type"],
                    "title": r["title"], "year": r["year"], "sub": "Avsnitt påbörjat" if r["show_key"] else str(r["year"] or ""),
                    "poster_url": poster_url(r["poster_path"], "w342") if r["poster_path"]
                    else (f"/api/local/plex/thumb/{r['item_rk']}" if r["thumb"] else None),
                    "watched": False, "progress": pct,
                    "left_min": round((r["duration"] - r["offset_ms"]) / 60000) if r["duration"] else None})
    return _dedupe_shows(out, 20)


def _seasonal(u, key, conn, today):
    """Säsongens lista ur bibliotekets titlar (jul, halloween, sommar …), annars höga betyg man inte sett."""
    rows = conn.execute("""SELECT i.rating_key, i.title, i.year, i.type, i.thumb, m.id AS mid, m.poster_path, m.genres,
        m.keywords, m.vote_average, m.vote_count FROM plex_items i LEFT JOIN movies m ON m.id=i.tmdb_id
        WHERE i.section_key=?""", (key,)).fetchall()
    watched = {r[0] for r in conn.execute("SELECT movie_id FROM watched WHERE user_id=?", (u["id"],))}

    def card(r):
        return {"rating_key": r["rating_key"], "open_key": r["rating_key"], "type": r["type"], "title": r["title"],
                "year": r["year"], "sub": str(r["year"] or ""),
                "poster_url": poster_url(r["poster_path"], "w342") if r["poster_path"]
                else (f"/api/local/plex/thumb/{r['rating_key']}" if r["thumb"] else None),
                "watched": r["mid"] in watched, "url": f"/movies/{r['mid']}" if r["mid"] else None}
    for when, title, kws, genres, rx in SEASONAL:
        if not when(today.tm_mon, today.tm_mday):
            continue
        hits = []
        for r in rows:
            k = {str(x.get("name", "")).lower() for x in _jl(r["keywords"]) if isinstance(x, dict)}
            g = set(_jl(r["genres"]))
            score = 2 * len(k & kws) + (1 if g & genres else 0) + (3 if rx and rx.search(r["title"] or "") else 0)
            if score:
                hits.append((score, (r["vote_average"] or 0) * min(1, (r["vote_count"] or 0) / 200), r))
        if len(hits) >= 4:
            hits.sort(key=lambda h: (h[0] >= 2, h[1]), reverse=True)
            return {"id": "seasonal", "title": title, "sub": "byts efter säsong", "items": [card(h[2]) for h in hits[:20]]}
    best = sorted((r for r in rows if r["mid"] and r["mid"] not in watched and (r["vote_count"] or 0) >= 200),
                  key=lambda r: r["vote_average"] or 0, reverse=True)[:20]
    if best:
        return {"id": "seasonal", "title": "Höga betyg du inte sett ⭐", "sub": "efter betyg på TMDB", "items": [card(r) for r in best]}
    return None


@route("/api/local/plex/sections/{key}/home", methods=("GET",))
async def local_plex_section_home(request):
    """Senaste i ett bibliotek, som i Plex: Fortsätt titta, Nyligen släppta, Nyligen tillagda och en säsongslista."""
    u, e = require_user(request)
    if e:
        return e
    key = request.path_params["key"]
    if key not in _user_section_keys(u):
        return err("Du har inte tillgång till det här biblioteket.", 403)
    conn = db.connect()
    sec = conn.execute("SELECT * FROM plex_sections WHERE key=?", (key,)).fetchone()
    if not sec:
        return err("Biblioteket finns inte.", 404)
    ck = (u["id"], key)
    hit = _home_cache.get(ck)
    if hit and time.time() - hit[0] < 60 and request.query_params.get("refresh") != "1":
        return ok(hit[1])
    local_user = accounts.is_local(u)
    lent = _borrowed(u, key)
    token = plex.ADMIN if (local_user or lent) else plex.tokens_for(u["id"])
    local = {r["rating_key"]: (r["tmdb_id"], r["poster_path"]) for r in conn.execute(
        "SELECT i.rating_key, i.tmdb_id, m.poster_path FROM plex_items i LEFT JOIN movies m ON m.id=i.tmdb_id "
        "WHERE i.section_key=?", (key,))}
    show = sec["type"] == "show"
    today = time.localtime()
    iso_today = time.strftime("%Y-%m-%d", today)

    def conv(lst):
        return [_row_item(it, local, local_user, lent, u["id"], sec["type"]) for it in lst]
    try:
        cont_q = None if (local_user or lent) else plex.section_query(token, key, "onDeck", limit=30)
        rel_q = plex.section_query(token, key, "all", {"type": "4" if show else "1", "sort": "originallyAvailableAt:desc"},
                                   limit=80 if show else 40)
        add_q = plex.section_query(token, key, "all", {"type": "4" if show else "1", "sort": "addedAt:desc"},
                                   limit=80 if show else 30)
        res = await asyncio.gather(*(q for q in (cont_q, rel_q, add_q) if q))
        if cont_q is None:
            res = [None] + list(res)
    except Exception as ex:  # noqa: BLE001
        log.warning("Senaste i biblioteket %s: %s", key, ex)
        return err("Kunde inte hämta från Plex.", 502)
    cont = _local_continue(u, key, conn) if res[0] is None else _dedupe_shows(conv(res[0]), 20)
    released = [i for i in conv(res[1]) if (i.get("released") or "") <= iso_today and i.get("released")]
    added = conv(res[2])
    if show:
        released, added = _dedupe_shows(released, 20), _dedupe_shows(added, 20)
    rows = [{"id": "continue", "title": "Fortsätt titta", "sub": None, "items": cont},
            {"id": "released", "title": "Nyligen sända" if show else "Nyligen släppta",
             "sub": "efter premiärdatum", "items": released[:20]},
            {"id": "added", "title": "Nyligen tillagda i " + sec["title"], "sub": "senast inlagt i Plex", "items": added[:20]}]
    sea = _seasonal(u, key, conn, today)
    if sea:
        rows.append(sea)
    data = {"key": key, "title": sec["title"], "type": sec["type"], "rows": [r for r in rows if r["items"]]}
    _home_cache[ck] = (time.time(), data)
    return ok(data)


@route("/api/local/plex/sections/{key}/genres", methods=("GET",))
def local_plex_section_genres(request):
    """De 20 vanligaste genrerna i biblioteket, med antal och en bakgrundsbild."""
    u, e = require_user(request)
    if e:
        return e
    key = request.path_params["key"]
    if key not in _user_section_keys(u):
        return err("Du har inte tillgång till det här biblioteket.", 403)
    conn = db.connect()
    sec = conn.execute("SELECT * FROM plex_sections WHERE key=?", (key,)).fetchone()
    if not sec:
        return err("Biblioteket finns inte.", 404)
    count, best = {}, {}
    for r in conn.execute("""SELECT m.genres, m.backdrop_path, m.vote_average, m.vote_count FROM plex_items i
            JOIN movies m ON m.id=i.tmdb_id WHERE i.section_key=?""", (key,)):
        score = (r["vote_average"] or 0) * min(1, (r["vote_count"] or 0) / 500)
        for g in _jl(r["genres"]):
            count[g] = count.get(g, 0) + 1
            if r["backdrop_path"] and score > best.get(g, (-1, None))[0]:
                best[g] = (score, r["backdrop_path"])
    top = sorted(count.items(), key=lambda kv: kv[1], reverse=True)[:20]
    return ok({"key": key, "title": sec["title"], "type": sec["type"],
               "genres": [{"name": g, "count": n, "image": poster_url(best[g][1], "w780") if g in best else None}
                          for g, n in top]})


@route("/api/local/plex/sync-recent", methods=("POST",))
async def local_plex_sync_recent(request):
    """Knappen "Synka senaste": lägger in det senast tillagda i Plex direkt och uppdaterar sett-status."""
    u, e = require_user(request)
    if e:
        return e
    try:
        added = await asyncio.wait_for(plex.sync_recent(), timeout=90)
    except Exception as ex:  # noqa: BLE001
        log.warning("Synka senaste: %s", ex)
        return err("Kunde inte synka med Plex.", 502)
    try:
        await plex.sync_watched(u["id"])
    except Exception as ex:  # noqa: BLE001
        log.info("Sett-historik efter snabbsynk: %s", ex)
    for k in [k for k in _latest_cache if k[0] == u["id"]]:
        _latest_cache.pop(k, None)
    return ok({"added": added})


# ------------------------------------------------------------------ uppspelning (strömmas från Plex)

def _custom_subs(user_id, rk):
    rows = db.connect().execute("SELECT id, name FROM user_subtitles WHERE user_id=? AND rating_key=? ORDER BY id",
                                (user_id, str(rk))).fetchall()
    return [{"id": r["id"], "name": r["name"]} for r in rows]


@route("/api/local/subs/{rk}", methods=("GET", "POST"))
async def local_subs(request):
    """Egna undertexter för en film/ett avsnitt (bara dina egna)."""
    u, e = require_user(request)
    if e:
        return e
    rk = request.path_params["rk"]
    if not plex.valid_rk(rk):
        return err("Okänd titel.", 404)
    if request.method == "GET":
        return ok(_custom_subs(u["id"], rk))
    if int(request.headers.get("content-length") or 0) > subtitles.MAX_BYTES:
        return err("Filen är för stor (högst 2 MB).", 413)
    raw = await request.body()
    if len(raw) > subtitles.MAX_BYTES:
        return err("Filen är för stor (högst 2 MB).", 413)
    name = (request.query_params.get("name") or "Egen undertext").strip()[:120] or "Egen undertext"
    try:
        vtt = subtitles.to_vtt(subtitles.decode(raw))
    except subtitles.SubtitleError as ex:
        return err(str(ex) or "Filen kunde inte läsas som undertext.", 400)
    conn = db.connect()
    n = conn.execute("SELECT COUNT(*) FROM user_subtitles WHERE user_id=? AND rating_key=?", (u["id"], rk)).fetchone()[0]
    if n >= subtitles.MAX_PER_TITLE:
        return err("Du har redan många egna undertexter för den här titeln. Ta bort någon först.", 400)
    cur = conn.execute("INSERT INTO user_subtitles (user_id, rating_key, name, vtt) VALUES (?,?,?,?)",
                       (u["id"], rk, name, vtt))
    conn.commit()
    return ok({"id": cur.lastrowid, "name": name, "subtitles": _custom_subs(u["id"], rk)})


@route("/api/local/subs/{rk}/{sid:int}", methods=("GET", "DELETE"))
def local_sub_file(request):
    u, e = require_user(request)
    if e:
        return e
    conn = db.connect()
    row = conn.execute("SELECT * FROM user_subtitles WHERE id=? AND user_id=? AND rating_key=?",
                       (request.path_params["sid"], u["id"], request.path_params["rk"])).fetchone()
    if not row:
        return err("Undertexten finns inte.", 404)
    if request.method == "DELETE":
        conn.execute("DELETE FROM user_subtitles WHERE id=?", (row["id"],))
        conn.commit()
        return ok({"ok": True})
    return Response(row["vtt"], media_type="text/vtt; charset=utf-8", headers={"Cache-Control": "no-store"})


def _play_candidates(u, rk):
    """Samma film/serie (samma TMDB-koppling) i de bibliotek personen har tillgång till, på alla Plex-servrar."""
    conn = db.connect()
    row = conn.execute("SELECT tmdb_id, type FROM plex_items WHERE rating_key=?", (rk,)).fetchone()
    if not row or not row["tmdb_id"]:
        return [rk]
    keys = set(_user_section_keys(u))
    out = [rk]
    for r in conn.execute("SELECT rating_key, section_key FROM plex_items WHERE tmdb_id=? AND type=? AND rating_key<>?",
                          (row["tmdb_id"], row["type"], rk)):
        if r["section_key"] in keys and plex.split(r["rating_key"])[0] and r["rating_key"] not in out:
            out.append(r["rating_key"])
    return out


@route("/api/local/play/{rk}", methods=("POST",))
async def local_play_start(request):
    u, e = require_user(request)
    if e:
        return e
    b = await body_json(request)
    try:
        def num(v):
            return int(v) if isinstance(v, (int, str)) and str(v).isdigit() else None
        at = b.get("at")
        at = int(at) if isinstance(at, (int, float)) and at >= 0 else None
        allowed = set(_user_section_keys(u)) if accounts.site_perms(u) and not u["is_admin"] else None
        # Plex-konto med egna behörigheter eller admin på sidan: bibliotek som inte delats i Plex spelas
        # med serverns token (shared = de som delats i Plex)
        shared = accounts.plex_shared(u["id"]) if not accounts.is_local(u) and not u["plex_owner"] \
            and (u["is_admin"] or accounts.site_perms(u)) else None
        rk = request.path_params["rk"]
        # Finns titeln på båda Plex-servrarna väljs en av dem (bara vid start – byte av spår stannar på samma)
        cands = [rk]
        if at is None and b.get("subtitle") is None and b.get("audio") is None:
            cands = await player.choose_order(u, _play_candidates(u, rk))
        d, last = None, None
        for i, cand in enumerate(cands):
            try:
                d = await player.start(u, cand, bool(b.get("from_start")), num(b.get("subtitle")), at,
                                       num(b.get("audio")), allowed, shared)
                break
            except Exception as ex:  # noqa: BLE001
                last = ex
                if i == len(cands) - 1:
                    raise
                log.info("Uppspelning av %s gick inte, provar nästa: %s", cand, ex)
        if d is None:
            raise last
        d["custom_subtitles"] = _custom_subs(u["id"], d["rating_key"])
        if at is None:
            stats.record_site_play(u["id"], d["rating_key"])
        return ok(d)
    except plex.PlexError as ex:
        return err(str(ex), 404)
    except Exception as ex:  # noqa: BLE001
        log.warning("Uppspelning kunde inte startas: %s", ex)
        return err("Kunde inte starta uppspelningen från Plex.", 502)


_PLEX_PATH = "/video/:/transcode/universal/"


def _rewrite_playlist(text, sid):
    """Gör alla adresser i spellistan relativa till den här servern och tar bort Plex-token."""
    out = []
    base = f"/api/local/play/s/{sid}/"
    for line in text.splitlines():
        if line and not line.startswith("#"):
            if "://" in line and _PLEX_PATH in line:
                line = base + line.split(_PLEX_PATH, 1)[1]
            elif line.startswith(_PLEX_PATH):
                line = base + line[len(_PLEX_PATH):]
            line = re.sub(r"([?&])X-Plex-Token=[^&]*&?", r"\1", line).rstrip("?&")
        elif 'URI="' in line:
            line = re.sub(r'URI="(?:https?://[^"]*?)?' + re.escape(_PLEX_PATH), 'URI="' + base, line)
            line = re.sub(r"X-Plex-Token=[^&\"]*&?", "", line)
        out.append(line)
    return "\n".join(out) + "\n"


@route("/api/local/play/s/{sid}/{path:path}", methods=("GET",))
async def local_play_proxy(request):
    u, e = require_user(request)
    if e:
        return e
    sid, path = request.path_params["sid"], request.path_params["path"]
    sess = player.get_session(sid, u["id"])
    if not sess:
        return err("Uppspelningen har gått ut. Starta igen.", 404)
    if ".." in path or path.startswith("/"):
        return Response(status_code=400)
    url = player.upstream_url(sess, path, request.url.query)
    headers = player._headers(sess["token"], sid)
    headers.pop("Accept", None)
    if request.headers.get("range"):
        headers["Range"] = request.headers["range"]
    client = plex.lan_client(httpx.Timeout(60, read=120))
    try:
        if path.endswith(".m3u8"):
            r = await client.get(url, headers=headers)
            await client.aclose()
            if r.status_code != 200:
                log.info("Plex svarade %s för %s", r.status_code, path)
                return Response(status_code=r.status_code if r.status_code in (400, 403, 404) else 502)
            if path == "start.m3u8" and sess.get("restore"):
                await player.restore_selection(sess)
            return Response(_rewrite_playlist(r.text, sid), media_type="application/vnd.apple.mpegurl",
                            headers={"Cache-Control": "no-store"})
        req = client.build_request("GET", url, headers=headers)
        r = await client.send(req, stream=True)
    except httpx.HTTPError as ex:
        await client.aclose()
        log.info("Strömning från Plex misslyckades: %s", ex)
        return Response(status_code=502)
    if r.status_code not in (200, 206):
        await r.aclose()
        await client.aclose()
        return Response(status_code=r.status_code if r.status_code in (400, 403, 404) else 502)

    async def body():
        try:
            async for chunk in r.aiter_bytes(64 * 1024):
                yield chunk
        finally:
            await r.aclose()
            await client.aclose()

    passthru = {k: v for k, v in r.headers.items() if k.lower() in ("content-length", "content-range", "accept-ranges")}
    passthru["Cache-Control"] = "no-store"
    return StreamingResponse(body(), status_code=r.status_code, headers=passthru,
                             media_type=r.headers.get("content-type", "video/mp2t"))


@route("/api/local/play/session/{sid}/timeline", methods=("POST",))
async def local_play_timeline(request):
    u, e = require_user(request)
    if e:
        return e
    sid = request.path_params["sid"]
    sess = player.get_session(sid, u["id"])
    if not sess:
        return JSONResponse({"detail": "Okänd uppspelning."}, status_code=404)
    b = await body_json(request)
    state = b.get("state") if b.get("state") in ("playing", "paused", "stopped") else "playing"
    t = int(float(b.get("time") or 0) * 1000)   # millisekunder från filmens början (startpunkt + spelad tid)
    await player.timeline(sess, sid, state, t)
    if state == "stopped":
        await player.stop(sess, sid)
    return ok({"ok": True})


@route("/api/local/plex/img", methods=("GET",))
async def local_plex_img(request):
    """Bild från Plex-servern (affischer för avsnitt m.m.). Bara bildvägar under /library/metadata tillåts."""
    path = request.query_params.get("path") or ""
    if not _IMG_PATH.match(path) or not plex.configured():
        return Response(status_code=404)
    try:
        status, ctype, content = await plex.thumb(path)
    except Exception:  # noqa: BLE001
        return Response(status_code=502)
    if status != 200:
        return Response(status_code=404)
    return Response(content, media_type=ctype, headers={"Cache-Control": "public, max-age=86400"})


@route("/api/local/plex/thumb/{rk}", methods=("GET",))
async def local_plex_thumb(request):
    rk = request.path_params["rk"]
    art = request.query_params.get("kind") == "art"
    row = db.connect().execute("SELECT thumb, art FROM plex_items WHERE rating_key=? LIMIT 1", (rk,)).fetchone()
    path = row and (row["art"] if art else row["thumb"])
    if not path or not plex.configured():
        return Response(status_code=404)
    try:
        status, ctype, content = await plex.thumb(path, *((1280, 720) if art else (300, 450)))
    except Exception:  # noqa: BLE001
        return Response(status_code=502)
    if status != 200:
        return Response(status_code=404)
    return Response(content, media_type=ctype, headers={"Cache-Control": "public, max-age=86400"})


@route("/api/local/plex/sync-status", methods=("GET",))
def local_plex_sync_status(request):
    u, e = require_user(request)
    if e:
        return e
    last = int(db.get_meta("plex_last_sync") or 0)
    return ok({"running": plex.SYNC_STATE["running"], "last_sync": last or None,
               "error": plex.SYNC_STATE["error"], "interval_hours": config.PLEX_LIBRARY_SYNC_HOURS,
               "can_sync_library": bool(u["is_admin"])})


@route("/api/local/plex/sync-movie", methods=("POST",))
async def local_plex_sync_movie(request):
    """Admin: knappen Synka nu på en film som är nedladdad men inte syns i Plex än. Plex söker igenom
    filmbiblioteken och sidan hämtar in det senast tillagda. Hittas filmen inte direkt bevakas den en timme."""
    u, e = require_user(request)
    if e:
        return e
    if not u["is_admin"]:
        return err("Bara administratörer kan synka biblioteket.", 403)
    if rate_limited(request, "sync-movie", 10, 300):
        return err("Vänta en stund innan du synkar igen.", 429)
    try:
        body = await request.json()
    except ValueError:
        body = {}
    try:
        mid = int(body.get("movie_id") or 0) or None
    except (TypeError, ValueError):
        mid = None
    if not plex.configured():
        return err("Plex är inte inställt.", 400)

    async def run():
        await plex._scan_sections({"movie"})
        await asyncio.sleep(8)                     # ge Plex en stund att läsa in nya filer
        return await plex.sync_recent(limit=60, types={"movie"})
    try:
        added = await asyncio.wait_for(run(), timeout=90)
    except Exception as ex:  # noqa: BLE001
        log.warning("Synka filmer: %s", ex)
        return err("Kunde inte synka med Plex just nu.", 502)
    found = bool(mid and db.connect().execute("SELECT 1 FROM plex_library WHERE tmdb_id=?", (mid,)).fetchone())
    if mid and not found:
        plex.watch_for(mid, "movie")
    requests_view.invalidate()
    log.info("%s synkade filmbiblioteket (%d nya)", u["username"], added)
    if found:
        detail = "Klart – filmen finns nu i Plex."
    elif mid:
        detail = ("Plex söker igenom filmbiblioteket. Filmen hittades inte än – sidan fortsätter leta "
                  "en stund och uppdaterar statusen när den dyker upp.")
    else:
        detail = f"Synkat – {added} nya titlar."
    return ok({"found": found, "added": added, "detail": detail})


@route("/api/local/plex/sync", methods=("POST",))
async def local_plex_sync(request):
    u, e = require_user(request)
    if e:
        return e
    if u["is_admin"]:
        if not plex.SYNC_STATE["running"]:
            plex.SYNC_STATE.update(running=True, started=int(time.time()), error=None)

            async def run():
                await plex.sync_all(claimed=True)
            _start_thread(run, "plex-sync-now")
    else:
        asyncio.create_task(_safe(plex.sync_watched(u["id"])))
    return ok({"started": True})


# ------------------------------------------------------------------ Filmsidans extrafunktioner och spel

@route("/api/v1/movies/{mid:int}/stills", methods=("GET",))
async def movie_stills(request):
    mid = request.path_params["mid"]
    limit = max(1, min(int(request.query_params.get("limit") or 20), 30))
    return ok({"stills": await extras.stills(mid, limit), "movie_id": mid})


@route("/api/v1/movies/{mid:int}/remix/options", methods=("GET",))
def movie_remix_options(request):
    row = _movie_row(request.path_params["mid"])
    if not row:
        return err("Not found", 404)
    return ok({"options": extras.remix_options(row), "vote_genre": None, "source_levels": []})


@route("/api/v1/movies/{mid:int}/remix", methods=("GET",))
async def movie_remix(request):
    row = _movie_row(request.path_params["mid"])
    if not row:
        return err("Not found", 404)
    key = request.query_params.get("dir") or ""
    st = UserState(uid(request))
    rows = await asyncio.to_thread(extras.remix, row, key, similar_rows)
    opt = next((o for o in extras.remix_options(row) if o["key"] == key), None)
    label = opt["label"] if opt else (extras.REMIX.get(key, (None, None, ""))[2])
    return ok({"results": [movie_card(r, st) for r in rows], "label": label, "key": key,
               "options": extras.remix_options(row), "movie": movie_card(row, st)})


@route("/api/v1/directors/{name}/known-for", methods=("GET",))
def director_known_for(request):
    name = request.path_params["name"]
    qp = request.query_params
    limit = max(1, min(int(qp.get("limit") or 3), 12))
    try:
        excl = int(qp.get("exclude_movie_id") or 0)
    except ValueError:
        excl = 0
    rows = db.connect().execute("""SELECT m.* FROM movie_people mp JOIN people p ON p.id = mp.person_id
        JOIN movies m ON m.id = mp.movie_id
        WHERE p.name = ? COLLATE NOCASE AND mp.role = 'director' AND m.id != ? AND m.poster_path IS NOT NULL
          AND COALESCE(m.media_type, 'movie') = 'movie'
        GROUP BY m.id ORDER BY m.vote_count DESC LIMIT ?""", (name, excl, limit)).fetchall()
    st = UserState(uid(request))
    return ok([movie_card(r, st) for r in rows])


def _game_name(request):
    g = request.path_params["game"]
    return g if g in extras.GAMES else None


@route("/api/v1/games/{game}/round", methods=("GET",))
async def game_round(request):
    g = _game_name(request)
    if not g:
        return err("Not found", 404)
    qp = request.query_params
    recent = set(re.split(r"[|,]", qp.get("recent") or ""))
    r = await extras.round_(g, qp.get("mode") or "hard", recent, _mask_names, qp.get("scope"), uid(request))
    return ok(r) if r else err("Inga filmer att spela med än.", 404)


@route("/api/v1/games/{game}/guess", methods=("POST",))
def game_guess(request):
    g = _game_name(request)
    if not g:
        return err("Not found", 404)
    b = body_sync(request)
    st = UserState(uid(request))
    try:
        mid = int(b.get("movie_id")) if b.get("movie_id") is not None else None
    except (TypeError, ValueError):
        mid = None
    try:
        streak = int(b.get("streak") or 0)
    except (TypeError, ValueError):
        streak = 0
    r = extras.guess(g, b.get("round_token"), mid, uid(request), lambda row: movie_card(row, st), streak)
    return ok(r) if r else err("Rundan har gått ut.", 409)


@route("/api/v1/games/{game}/end", methods=("POST",))
def game_end(request):
    g = _game_name(request)
    if not g:
        return err("Not found", 404)
    b = body_sync(request)
    st = UserState(uid(request))
    r = extras.end(g, b.get("round_token"), lambda row: movie_card(row, st))
    return ok(r) if r else err("Rundan har gått ut.", 409)


@route("/api/v1/games/{game}/me", methods=("GET",))
def game_me(request):
    g = _game_name(request)
    return ok(extras.me(g, uid(request))) if g else err("Not found", 404)


@route("/api/v1/games/{game}/leaderboard", methods=("GET",))
def game_leaderboard(request):
    g = _game_name(request)
    return ok(extras.leaderboard(g, request.query_params.get("period") or "week", uid(request))) if g else err("Not found", 404)


# ------------------------------------------------------------------ The Fixer (filmchatt via OpenAI)

@route("/api/v1/chat/status", methods=("GET",))
def chat_status(request):
    u = current_user(request)
    rem = fixer.remaining_all(u["id"]) if u else {}
    return ok(dict({"enabled": fixer.enabled(), "authenticated": bool(u), "daily_limit": fixer.LANES["standard"]["daily"] or None,
                    "deep_available": True, "engines": []}, **rem))


@route("/api/v1/chat/config", methods=("GET",))
def chat_config(request):
    return ok({"enabled": fixer.enabled(), "engines_v2": fixer.engines_v2()})


@route("/api/v1/chat/quota-status", methods=("GET",))
def chat_quota(request):
    u = current_user(request)
    return ok({"global": {"messages_today": fixer.total_today(), "daily_limit": None},
               "user": {"messages_today": fixer.used_today(u["id"]) if u else 0}})


@route("/api/v1/chat/history", methods=("GET",))
def chat_history(request):
    u, e = require_user(request)
    if e:
        return e
    return ok({"messages": fixer.history(u["id"], request.query_params.get("limit") or 40)})


@route("/api/v1/chat/report", methods=("POST",))
def chat_report(request):
    u, e = require_user(request)
    if e:
        return e
    b = body_sync(request)
    fixer.report(u["id"], b.get("prompt"), b.get("reply"), b.get("reason"), b.get("note"))
    return ok({"ok": True})


def _fixer_err(msg, status, code, retry=None):
    d = {"detail": msg, "message": msg, "code": code}
    if retry:
        d["retry_after_s"] = retry
    return JSONResponse(d, status_code=status)


@route("/api/v1/chat", methods=("POST",))
@route("/api/v1/chat/", methods=("POST",))
async def chat_send(request):
    u, e = require_user(request)
    if e:
        return e
    if not fixer.enabled():
        return _fixer_err("The Fixer är inte påslagen. Lägg in OPENAI_API_KEY på containern.", 503, "disabled")
    b = await body_json(request)
    msg = str(b.get("message") or "").strip()
    if not msg:
        return _fixer_err("Skriv något först.", 400, "empty")
    ln = fixer.lane(str(b.get("engine") or b.get("level") or "standard"))
    if fixer.remaining(u["id"], ln) == 0:
        d = {"detail": "Dagens sökningar på den här nivån är slut.", "message": "Dagens sökningar på den här nivån är slut.",
             "code": "daily_cap"}
        d.update(fixer.remaining_all(u["id"]))
        return JSONResponse(d, status_code=429)
    st = UserState(u["id"])
    try:
        res = await fixer.ask(u["id"], msg, b.get("history") or [], lambda r: movie_card(r, st), ln)
    except fixer.FixerError as ex:
        return _fixer_err(str(ex), ex.status, ex.code, ex.retry_after)
    return ok(res)


# ------------------------------------------------------------------ allt annat

async def api_fallback(request):
    """Funktioner från originalet som inte finns här (spel, chatt, partner m.m.) får tomma svar."""
    if request.method == "GET":
        return ok([])
    if request.url.path.startswith(("/api/v1/me/", "/api/v1/user-lists/")) and not current_user(request):
        return err("Authentication required.", 401)
    return ok({"ok": True})


# ------------------------------------------------------------------ start

def _start_thread(coro_fn, name):
    """Kör ett asynkront jobb i en egen tråd (egen event-loop och databasanslutning)."""
    import threading

    def run():
        try:
            asyncio.run(coro_fn())
        except Exception as ex:  # noqa: BLE001
            log.warning("%s misslyckades: %s", name, ex)
    threading.Thread(target=run, name=name, daemon=True).start()


def _run_import_thread(limit):
    # Egen tråd med egen event-loop och egen databasanslutning, så att webbservern
    # svarar som vanligt medan importen och listbygget pågår.
    asyncio.run(tmdb_import.run(limit))


async def import_if_empty():
    conn = db.connect()
    count = conn.execute("SELECT COUNT(*) FROM movies").fetchone()[0]
    unfinished = db.get_meta("import_status") == "running"
    if (count == 0 or unfinished) and tmdb_import.configured():
        log.info("Startar import från TMDB i bakgrunden (max %d filmer, %d finns redan).",
                 tmdb_import.MAX_MOVIES, count)
        await asyncio.to_thread(_run_import_thread, tmdb_import.MAX_MOVIES)
    elif count == 0:
        log.warning("Databasen är tom och TMDB_TOKEN saknas – sidan kommer att vara tom.")
    elif conn.execute("SELECT COUNT(*) FROM lists WHERE kind != 'curated'").fetchone()[0] == 0:
        log.info("Inga listor finns – bygger listor.")
        await asyncio.to_thread(tmdb_import.build_lists_standalone)

_INFLIGHT = {}     # id(scope) -> (metod sökväg, start) för vakten nedan


async def _loop_watchdog():
    """Loggar när event loopen stått still (då svarar servern inte alls och HAProxy ger 503) och vilka anrop som pågick."""
    while True:
        t = time.monotonic()
        await asyncio.sleep(0.5)
        lag = time.monotonic() - t - 0.5
        if lag > 1.0:
            now = time.monotonic()
            busy = sorted(((now - st, p) for p, st in _INFLIGHT.values()), reverse=True)[:5]
            log.warning("Servern stod still %.1f s. Pågående anrop: %s", lag,
                        ", ".join(f"{p} ({d:.1f} s)" for d, p in busy) or "inga (bakgrundsjobb)")


@contextlib.asynccontextmanager
async def lifespan(app):
    bg.set_main_loop()
    app.state.fd_watchdog = asyncio.create_task(_loop_watchdog())   # referens kvar så att den inte städas bort
    db.init()
    accounts.migrate_limits()
    userlists.init()
    explore.init()
    plexcoll.init()
    riddle.init()
    prefs.init()
    taste.init()
    try:
        plex.seal_stored_tokens()
    except Exception as ex:  # noqa: BLE001
        log.warning("Kunde inte kryptera sparade Plex-token: %s", ex)
    prepare_web()
    tasks = [asyncio.create_task(_safe(import_if_empty()))]
    if imdb.ENABLED:
        # IMDb-importen packar upp och sparar hundratusentals rader: egen tråd så att sidan svarar under tiden
        _start_thread(imdb.loop, "imdb")
    tasks.append(asyncio.create_task(_safe(curated.loop())))
    calendar_view.REQUEST_FN = do_request
    tasks.append(asyncio.create_task(_safe(calendar_view.loop())))
    tasks.append(asyncio.create_task(_safe(swipe.loop())))
    newsletter.KEYS_FN = _visible_section_keys
    tasks.append(asyncio.create_task(_safe(newsletter.loop())))
    if plex.configured():
        _start_thread(plex.sync_loop, "plex-sync")
        _start_thread(plex.watch_loop, "plex-bevakning")
        _start_thread(activity.loop, "plex-aktivitet")
    if lifecycle.configured():
        _start_thread(lifecycle.loop, "library-lifecycle")
    if tmdb_import.configured():
        _start_thread(tmdb_import.refresh_loop, "tmdb-nya-filmer")
    if pfsense.configured():
        tasks.append(asyncio.create_task(_safe(pfsense.loop())))
    tasks.append(asyncio.create_task(_safe(notices.loop())))
    tasks.append(asyncio.create_task(_safe(quotes.loop())))
    tasks.append(asyncio.create_task(_safe(asyncio.to_thread(_quiz_pool))))  # bygg quiz-urvalet i förväg
    _start_thread(_lists_loop, "listor")  # egen tråd (importerar filmer från TMDB) – TSPDT, Sight and Sound, priser, Criterion, A24, böcker
    tasks.append(asyncio.create_task(_safe(listsv.loop())))  # svenska listnamn (via OpenAI om nyckel finns)
    yield
    for t in tasks:
        t.cancel()


async def _lists_loop():
    await critics.sync()
    while True:
        try:
            await awards.sync()
        except Exception:  # noqa: BLE001
            log.exception("Samlingar och priser")
        await asyncio.sleep(86400)


# ------------------------------------------------------------------ spärr: inloggning krävs

PUBLIC_EXACT = {"/healthz", "/plex-login", "/api/local/plex/pin", "/api/local/session", "/api/local/login-art", "/api/local/login/email", "/api/local/login/email/code", "/api/v1/auth/refresh",
                "/api/v1/auth/logout", "/__fd/pass", "/api/v1/pass-trade", "/favicon.svg", "/favicon.ico",
                "/manifest.json", "/robots.txt", "/apple-touch-icon.png", "/sw.js"}
PUBLIC_PREFIX = ("/api/local/plex/pin/", "/inbjudan/", "/api/local/invite/", "/local/", "/static/", "/v/", "/fonts/", "/icon-")


def is_public(path):
    return path in PUBLIC_EXACT or path.startswith(PUBLIC_PREFIX)


_CSP = None
_LOGIN_HTML = None


def login_page():
    """Inloggningssidan, med sidans adress i förhandsvisningen (Open Graph) när länken delas."""
    global _LOGIN_HTML
    if _LOGIN_HTML is None:
        with open(os.path.join(LOCAL, "plex-login.html"), encoding="utf-8") as fh:
            _LOGIN_HTML = local_url_html(fh.read().replace("__PUBLIC_URL__", config.PUBLIC_URL))
    return HTMLResponse(_LOGIN_HTML, headers={"Cache-Control": "no-store"})


def _inline_script_hashes(path):
    """SHA-256 för sidans inbäddade <script> (utan src), så att just de – och inga andra – får köras."""
    import base64
    import hashlib
    try:
        html = open(path, encoding="utf-8").read()
    except OSError:
        return set()
    out = set()
    for m in re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S | re.I):
        digest = hashlib.sha256(m.group(1).encode("utf-8")).digest()
        out.add("'sha256-" + base64.b64encode(digest).decode() + "'")
    return out


def _sf_frame_src():
    """StreamForge får visas i en ram på adminsidan /streamforge."""
    out = []
    for url in (config.STREAMFORGE_URL,):
        m = re.match(r"(https?://[^/]+)", url or "")
        if m and m.group(1) not in out:
            out.append(m.group(1))
    return "".join(" " + o for o in out)


def content_security_policy():
    """Regler för vad webbläsaren får ladda och köra (räknas ut en gång efter att sidan förberetts)."""
    global _CSP
    if config.CSP_MODE == "off":
        return None
    if _CSP is None:
        hashes = _inline_script_hashes(os.path.join(WEB, "index.html")) | \
            _inline_script_hashes(os.path.join(LOCAL, "plex-login.html"))
        _CSP = "; ".join([
            "default-src 'self'",
            "script-src 'self' " + " ".join(sorted(hashes)),
            "style-src 'self' 'unsafe-inline'",
            "img-src 'self' data: blob: https:",
            "media-src 'self' blob:",
            "connect-src 'self'",
            "font-src 'self' data:",
            "frame-src https://www.youtube.com https://www.youtube-nocookie.com" + _sf_frame_src(),
            "worker-src 'self' blob:",
            "manifest-src 'self'",
            "object-src 'none'",
            "base-uri 'self'",
            "form-action 'self'",
            "frame-ancestors 'self'",
        ])
    return _CSP


PASSWORD_CHANGE_PATHS = {"/api/local/account", "/api/local/account/password", "/api/v1/auth/logout",
                         "/api/v1/auth/refresh", "/api/local/session", "/api/local/config"}


_CSRF_GET = {"/api/local/session"}     # GET som byter ut tokens: får inte heller startas från en annan webbplats


def _origin_host(url):
    url = (url or "").strip().lower()
    if "://" not in url:
        return None
    scheme, rest = url.split("://", 1)
    host = rest.split("/", 1)[0]
    if ":" not in host.rsplit("]", 1)[-1]:
        host += ":443" if scheme == "https" else ":80"
    return host


def _cross_site(request):
    """Kom anropet från en annan webbplats? Moderna webbläsare säger det i Sec-Fetch-Site; äldre skickar Origin.
    Anrop utan någon av dem (appar, curl, webhooks från servrar) räknas inte – de kan inte bära med sig någon
    annans cookie."""
    sfs = (request.headers.get("sec-fetch-site") or "").lower()
    if sfs in ("cross-site", "same-site"):
        return True
    if sfs in ("same-origin", "none"):
        return False
    origin = request.headers.get("origin")
    if not origin:
        return False
    if origin.strip().lower() == "null":
        return True
    o = _origin_host(origin)
    allowed = {_origin_host(config.PUBLIC_URL)}
    host = request.headers.get("host")
    if host:
        allowed.add(_origin_host(f"{request.url.scheme}://{host}"))
        # Bakom en proxy som avslutar https kan schemat här vara http
        allowed.add(_origin_host(f"https://{host}"))
    return o not in allowed


class SecurityMiddleware:
    """Kräver giltig Plex-inloggning (token eller sessionscookie) för allt utom inloggningssidan och
    sidans statiska filer, och lägger till säkerhetsrubriker."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope, receive)
        path = scope["path"]
        https = request.url.scheme == "https"     # X-Forwarded-Proto räknas bara från TRUSTED_PROXIES

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                extra = [(b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"strict-origin-when-cross-origin"),
                         (b"x-frame-options", b"SAMEORIGIN"), (b"x-robots-tag", b"noindex, nofollow"),
                         (b"permissions-policy", b"camera=(), microphone=(), geolocation=()")]
                csp = content_security_policy()
                if csp:
                    name = b"content-security-policy-report-only" if config.CSP_MODE == "report" \
                        else b"content-security-policy"
                    extra.append((name, csp.encode()))
                if https:
                    extra.append((b"strict-transport-security", b"max-age=31536000"))
                headers.extend(extra)
            await send(message)

        bid = blocklist.check_ip(request.client.host if request.client else None)
        if bid:
            blocklist.hit(bid)
            if path.startswith("/api/"):
                resp = JSONResponse({"detail": "Åtkomst nekad.", "code": "blocked"}, status_code=403)
            else:
                resp = HTMLResponse("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                                    "<title>Åtkomst nekad</title><body style='font-family:sans-serif;background:#0b0b0e;"
                                    "color:#ddd;display:grid;place-items:center;min-height:90vh'><p>Åtkomst nekad.</p>",
                                    status_code=403)
            resp.headers["Cache-Control"] = "no-store"
            return await resp(scope, receive, send_with_headers)
        if path.startswith("/api/") and (request.method not in ("GET", "HEAD", "OPTIONS") or path in _CSRF_GET) \
                and _cross_site(request):
            # Skydd mot CSRF: anrop som ändrar något får bara komma från sidan själv (inte från en annan
            # webbplats eller underdomän, även om webbläsaren skickar med sessionscookien)
            log.warning("Anrop från annan webbplats stoppat: %s %s (Origin %s)", request.method, path,
                        request.headers.get("origin"))
            resp = JSONResponse({"detail": "Anropet kom från en annan webbplats och stoppades.", "code": "cross_site"},
                                status_code=403)
            return await resp(scope, receive, send_with_headers)
        # Inloggningskollen läser (och ibland skriver "senast använd") i databasen: körs i en arbetstråd så att
        # ett skrivlås från Plex-synken eller en import inte får hela servern att stå still
        user = None if is_public(path) else await bg.run_db(auth.user_from_request, request)
        if user and user["must_change_password"] and path not in PASSWORD_CHANGE_PATHS:
            # Tillfälligt lösenord: inget annat får göras förrän ett eget lösenord är valt
            if path.startswith("/api/"):
                resp = JSONResponse({"detail": "Välj ett eget lösenord först.", "code": "password_change_required"},
                                    status_code=403)
            else:
                resp = RedirectResponse("/plex-login?change=1", status_code=302)
                resp.headers["Cache-Control"] = "no-store"
            return await resp(scope, receive, send_with_headers)
        if not is_public(path) and not user:
            if path.startswith("/api/"):
                resp = JSONResponse({"detail": "Authentication required.", "code": "login_required"}, status_code=401)
            elif request.method == "GET" and not re.search(r"\.(js|css|png|jpg|jpeg|svg|ico|webp|woff2?|json|map|txt|xml)$", path):
                # Visa inloggningen direkt på adressen som besökaren skrev (t.ex. blomback.me) i stället för att
                # byta adress till /plex-login; efter inloggningen laddas samma adress om
                resp = login_page()
            else:
                resp = Response(status_code=401)
            return await resp(scope, receive, send_with_headers)
        scope["fd_uid"] = user["id"] if user else None
        key = id(scope)
        _INFLIGHT[key] = (f"{request.method} {path}", time.monotonic())
        try:
            return await self.app(scope, receive, send_with_headers)
        finally:
            _INFLIGHT.pop(key, None)


class DedupeMiddleware:
    """Originalappen (färdigbyggd) frågar ofta efter exakt samma sak flera gånger när en sida laddas, t.ex.
    söklistan upp till fem gånger på /movies. Identiska GET-anrop till /api/v1/ från samma användare som
    kommer samtidigt (eller inom WINDOW sekunder) räknas bara ut en gång – de andra får samma svar.
    Allt som ändrar något (POST/PUT/PATCH/DELETE) från användaren tömmer användarens sparade svar direkt."""
    WINDOW = 1.5
    MAX_BODY = 4 * 1024 * 1024

    def __init__(self, app):
        self.app = app
        self.entries = {}          # (uid, path, query) -> (tid, future med [meddelanden] eller None)

    def _drop(self, uid):
        for k in [k for k in self.entries if k[0] == uid]:
            self.entries.pop(k, None)

    def _prune(self, now):
        if len(self.entries) > 300:
            for k, (t, f) in list(self.entries.items()):
                if f.done() and now - t > self.WINDOW:
                    self.entries.pop(k, None)

    @staticmethod
    async def _replay(msgs, send):
        for m in msgs:
            await send(dict(m, headers=list(m["headers"])) if "headers" in m else dict(m))

    async def __call__(self, scope, receive, send):
        uid = scope.get("fd_uid") if scope["type"] == "http" else None
        if uid is None or not scope["path"].startswith("/api/v1/"):
            return await self.app(scope, receive, send)
        if scope["method"] != "GET":
            self._drop(uid)
            try:
                return await self.app(scope, receive, send)
            finally:
                self._drop(uid)    # GET som startade under ändringen kan ha gammal data
        key = (uid, scope["path"], scope.get("query_string", b""))
        now = time.monotonic()
        hit = self.entries.get(key)
        if hit and (not hit[1].done() or now - hit[0] < self.WINDOW):
            try:
                msgs = await asyncio.shield(hit[1])
            except Exception:  # noqa: BLE001
                msgs = None
            if msgs:
                return await self._replay(msgs, send)
        fut = asyncio.get_running_loop().create_future()
        entry = (now, fut)
        self.entries[key] = entry
        self._prune(now)
        msgs, size, ok_ = [], 0, True

        async def capture(m):
            nonlocal size, ok_
            if ok_:
                if m["type"] == "http.response.start":
                    hdrs = list(m.get("headers") or [])
                    if m.get("status") != 200 or any(h[0].lower() == b"set-cookie" for h in hdrs):
                        ok_ = False
                    msgs.append({"type": m["type"], "status": m.get("status", 200), "headers": hdrs})
                elif m["type"] == "http.response.body":
                    size += len(m.get("body", b""))
                    ok_ = size <= self.MAX_BODY
                    msgs.append({"type": m["type"], "body": m.get("body", b""), "more_body": m.get("more_body", False)})
            await send(m)

        try:
            await self.app(scope, receive, capture)
        finally:
            good = ok_ and msgs and not msgs[-1].get("more_body")
            if not fut.done():
                fut.set_result(msgs if good else None)
            if not good and self.entries.get(key) is entry:
                self.entries.pop(key, None)


ROUTES.append(Route("/{path:path}", spa, methods=["GET", "POST", "PUT", "PATCH", "DELETE"]))
# GZip i farten för allt som inte redan är komprimerat (API-svar m.m.); bilder, video och typsnitt hoppas över
app = Starlette(routes=ROUTES, lifespan=lifespan,
                middleware=[Middleware(GZipMiddleware, minimum_size=1000, compresslevel=6), Middleware(SecurityMiddleware), Middleware(DedupeMiddleware)])


def main():
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stdout)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # X-Forwarded-For/-Proto räknas bara från betrodda proxyer (t.ex. HAProxy i pfSense), annars kan vem
    # som helst ange en falsk IP-adress och slippa förbi spärrarna
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "80")), proxy_headers=bool(config.TRUSTED_PROXIES),
                forwarded_allow_ips=config.TRUSTED_PROXIES or "127.0.0.1", log_level="warning")


if __name__ == "__main__":
    main()
