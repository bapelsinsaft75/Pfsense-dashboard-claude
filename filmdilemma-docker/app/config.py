"""Inställningar som läses från miljövariabler."""
import os
import re
import secrets

from . import db


def env(name, default=""):
    return os.environ.get(name, default).strip()


PUBLIC_URL = env("PUBLIC_URL", "http://192.168.2.50").rstrip("/")
WATCH_REGION = env("WATCH_REGION", "SE").upper()
REQUIRE_LOGIN = True   # sidan kräver alltid Plex-inloggning (första man ser är "Logga in via Plex")

PLEX_URL = env("PLEX_URL").rstrip("/")
PLEX_TOKEN = env("PLEX_TOKEN")
# Valfri andra Plex-server (t.ex. en till server med egna bibliotek). Dess bibliotek och titlar får prefixet "s2:".
PLEX_URL_2 = env("PLEX_URL_2").rstrip("/")
PLEX_TOKEN_2 = env("PLEX_TOKEN_2")
PLEX_NAME_2 = env("PLEX_NAME_2")
PLEX_SYNC_MINUTES = int(env("PLEX_SYNC_MINUTES", "30") or 30)              # sett-historik och Seerr-status
ACTIVITY_POLL_SECONDS = int(env("ACTIVITY_POLL_SECONDS", "60") or 0)      # pågående uppspelningar till statistiken (0 = av)
PLEX_LIBRARY_SYNC_HOURS = float(env("PLEX_LIBRARY_SYNC_HOURS", "12") or 12)  # biblioteken (filmer/serier i Plex)

# Seerr (seerr.dev) – efterföljaren till Overseerr/Jellyseerr, samma API. OVERSEERR_* fungerar som alias.
SEERR_URL = (env("SEERR_URL") or env("OVERSEERR_URL")).rstrip("/")
SEERR_API_KEY = env("SEERR_API_KEY") or env("OVERSEERR_API_KEY")
OVERSEERR_URL, OVERSEERR_API_KEY = SEERR_URL, SEERR_API_KEY
RADARR_URL = env("RADARR_URL").rstrip("/")
# pfSense (REST API-paketet pfSense-pkg-RESTAPI v2): blockerade IP-adresser skrivs till ett alias
# E-post (för inbjudningar och veckobrevet). SMTP_SECURITY: starttls (587), ssl (465) eller none
SMTP_HOST = env("SMTP_HOST")
SMTP_PORT = int(env("SMTP_PORT", "0") or 0)
SMTP_USERNAME = env("SMTP_USERNAME")
SMTP_PASSWORD = env("SMTP_PASSWORD")
SMTP_FROM = env("SMTP_FROM")
SMTP_SECURITY = (env("SMTP_SECURITY", "starttls") or "starttls").lower()

# Uppdatera Filmkväll från webbsidan (bara Plex-serverns ägare, med kod till e-posten).
# UPDATE_URL pekar på ett uppdateringsverktyg med HTTP-API, t.ex. Watchtower: http://watchtower:8080/v1/update
# UPDATE_TOKEN är verktygets API-token (skickas som Bearer). Tom UPDATE_URL = funktionen är avstängd.
UPDATE_URL = env("UPDATE_URL")
UPDATE_TOKEN = env("UPDATE_TOKEN")
UPDATE_IMAGE = env("UPDATE_IMAGE", "ghcr.io/bapelsinsaft75/filmdilemma")
APP_BUILD = env("APP_BUILD", "dev")

PFSENSE_URL = env("PFSENSE_URL").rstrip("/")
# StreamForge (adminsidan /streamforge visar den inbäddad). Bara http(s)-adresser godtas.
STREAMFORGE_URL = env("STREAMFORGE_URL").strip().rstrip("/")
if not re.fullmatch(r"https?://[A-Za-z0-9.\-]+(:\d+)?(/[^\s\"'<>]*)?", STREAMFORGE_URL or ""):
    STREAMFORGE_URL = ""
# Nattlig kontroll av Plex-konton (lokal tid i TZ, standard Europe/Stockholm): timme 0–23
TZ = env("TZ", "Europe/Stockholm") or "Europe/Stockholm"
NIGHTLY_HOUR = int(env("NIGHTLY_HOUR", "3") or 3)
PFSENSE_API_KEY = env("PFSENSE_API_KEY")
PFSENSE_ALIAS = env("PFSENSE_ALIAS", "filmkvall_block") or "filmkvall_block"
PFSENSE_VERIFY_TLS = env("PFSENSE_VERIFY_TLS", "off").lower() in ("1", "on", "true", "yes")
RADARR_API_KEY = env("RADARR_API_KEY")
# mdblist.com: API-nyckel för att importera listor (mdblist.com → Preferences → API key). Valfri: publika listor
# försöks annars utan nyckel. Skickas bara till api.mdblist.com och loggas aldrig.
MDBLIST_API_KEY = env("MDBLIST_API_KEY").strip()
RADARR_ROOT_FOLDER = env("RADARR_ROOT_FOLDER")
RADARR_QUALITY_PROFILE = env("RADARR_QUALITY_PROFILE")
# Sonarr: serier som e-postkonton önskar (filmer går till Radarr)
SONARR_URL = env("SONARR_URL").rstrip("/")
SONARR_API_KEY = env("SONARR_API_KEY")
SONARR_ROOT_FOLDER = env("SONARR_ROOT_FOLDER")
SONARR_QUALITY_PROFILE = env("SONARR_QUALITY_PROFILE")
# Valfritt: qBittorrent för detaljerad nedladdningsstatus på Requests-sidan (hastighet, tid kvar, källor)
QBITTORRENT_URL = env("QBITTORRENT_URL").rstrip("/")
QBITTORRENT_USERNAME = env("QBITTORRENT_USERNAME")
QBITTORRENT_PASSWORD = env("QBITTORRENT_PASSWORD")


def _qbit_instances():
    """En eller flera qBittorrent: QBITTORRENT_* och QBITTORRENT2_* (QBITTORRENT3_* osv. går också)."""
    out = []
    for n in ("", "2", "3", "4"):
        url = env(f"QBITTORRENT{n}_URL").rstrip("/")
        default = {"": "Peters qBittorrent", "2": "Alex qBittorrent"}.get(n, f"qBittorrent {n}")
        out.append({"id": f"qbittorrent{n}", "env": f"QBITTORRENT{n}", "url": url,
                    "username": env(f"QBITTORRENT{n}_USERNAME"), "password": env(f"QBITTORRENT{n}_PASSWORD"),
                    "name": env(f"QBITTORRENT{n}_NAME") or default})
    # Visa installation 2 i inställningarna även när den inte är ifylld; 3 och 4 bara om de används
    return [q for i, q in enumerate(out) if q["url"] or i < 2]


QBITTORRENTS = _qbit_instances()


def _torrent_feeds():
    """RSS-flöden för menyn Nytt: TORRENT_RSS_URL, TORRENT_RSS2_URL, TORRENT_RSS3_URL ... (adresserna innehåller
    ofta en personlig nyckel och visas därför aldrig i webbläsaren)."""
    out = []
    kinds = {"film": "movie", "filmer": "movie", "movie": "movie", "movies": "movie",
             "tv": "tv", "serie": "tv", "serier": "tv", "series": "tv", "show": "tv", "shows": "tv"}
    for n in ["", "2", "3", "4", "5", "6", "7", "8"]:
        url = env(f"TORRENT_RSS{n}_URL")
        if url:
            # TORRENT_RSS{n}_KIND = film | tv: flödet innehåller bara filmer eller bara serier (tomt = gissa per inlägg)
            kind = kinds.get((env(f"TORRENT_RSS{n}_KIND") or "").strip().lower())
            out.append({"id": f"rss{n or 1}", "url": url, "name": env(f"TORRENT_RSS{n}_NAME") or f"Flöde {n or 1}", "kind": kind})
    return out


TORRENT_FEEDS = _torrent_feeds()
TORRENT_QBITTORRENT = env("TORRENT_QBITTORRENT")              # vilken qBittorrent (t.ex. qbittorrent2); standard: den första
TORRENT_CATEGORY_MOVIES = env("TORRENT_CATEGORY_MOVIES", "radarr") or "radarr"
TORRENT_CATEGORY_TV = env("TORRENT_CATEGORY_TV", "sonarr") or "sonarr"

# Betrodda proxyer (t.ex. pfSense med HAProxy): IP-adresser/nät, kommaseparerade. Bara härifrån räknas
# X-Forwarded-For och X-Forwarded-Proto. Tomt = sidan nås direkt, inga proxyuppgifter godtas.
TRUSTED_PROXIES = ",".join(x.strip() for x in env("TRUSTED_PROXIES").split(",") if x.strip())

# Adminsidorna (Användare, Anslutningar) går bara att använda från dessa nät. Standard: hemmanät (privata
# adresser). "any" = varifrån som helst. Bakom HAProxy måste TRUSTED_PROXIES vara satt, annars ser alla
# besökare ut att komma från pfSense (ett privat nät).
# 100.64.0.0/10 (CGNAT) ingår inte längre som standard: där finns även mobiloperatörers kunder. Använder du
# Tailscale eller liknande, lägg till nätet själv i ADMIN_NETWORKS.
ADMIN_NETWORKS = env("ADMIN_NETWORKS", "192.168.0.0/16,10.0.0.0/8,172.16.0.0/12,127.0.0.0/8,::1/128,fc00::/7")

# Content-Security-Policy: "enforce" (standard), "report" (bara varna i webbläsarens konsol) eller "off"
CSP_MODE = (env("CSP_MODE", "enforce") or "enforce").lower()
OMDB_API_KEY = env("OMDB_API_KEY")
# Hur "Request movie/show" fungerar:
#   watchlist (standard) – lägg titeln på den inloggades Plex-watchlist; Seerr:s "Plex Watchlist Sync" önskar den
#   seerr               – skicka önskan direkt till Seerr (eller Radarr) via API
REQUEST_MODE = (env("REQUEST_MODE", "watchlist") or "watchlist").lower()
# Seerr-användare som alla Plex-kontons önskningar skickas genom (t.ex. "filmkvall"). Då behöver bara den
# användaren ha rätt behörigheter i Seerr. Sidan håller själv reda på vem som önskade vad.
SEERR_REQUEST_USER = env("SEERR_REQUEST_USER").strip()
PLEX_DISCOVER_URL = env("PLEX_DISCOVER_URL", "https://discover.provider.plex.tv").rstrip("/")
PLEX_METADATA_URL = env("PLEX_METADATA_URL", "https://metadata.provider.plex.tv").rstrip("/")       # valfri, för IMDb-betyg när Plex saknar dem


_SECRET = None


def secret_key():
    """Nyckeln som signerar inloggningar och krypterar sparade Plex-token.
    SECRET_KEY (miljövariabel) används i första hand. Annars sparas nyckeln i filen secret.key i datamappen –
    inte i databasen, så att en kopia av databasen inte räcker för att förfalska inloggningar. En nyckel som
    tidigare låg i databasen flyttas dit (inloggningarna fortsätter gälla)."""
    global _SECRET
    if _SECRET:
        return _SECRET
    key = env("SECRET_KEY")
    if not key:
        path = os.path.join(db.DATA_DIR, "secret.key")
        try:
            with open(path, encoding="utf-8") as fh:
                key = fh.read().strip()
        except FileNotFoundError:
            key = ""
        old = db.get_meta("secret_key")
        if not key:
            key = old or secrets.token_urlsafe(48)
            try:
                os.makedirs(db.DATA_DIR, exist_ok=True)
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(key)
            except FileExistsError:
                with open(path, encoding="utf-8") as fh:      # en annan tråd hann före
                    key = fh.read().strip()
            except OSError:
                # Går inte att skriva filen: behåll nyckeln i databasen hellre än att alla loggas ut
                if not old:
                    db.set_meta("secret_key", key)
                _SECRET = key
                return key
        if old:
            conn = db.connect()
            conn.execute("DELETE FROM meta WHERE key='secret_key'")
            conn.commit()
    _SECRET = key
    return key


def plex_client_id():
    cid = db.get_meta("plex_client_id")
    if not cid:
        cid = "filmdilemma-local-" + secrets.token_hex(8)
        db.set_meta("plex_client_id", cid)
    return cid


def plex_machine_id():
    return db.get_meta("plex_machine_id")


def plex_web_url(rating_key):
    rk = str(rating_key or "")
    mid = plex_machine_id()
    if rk.startswith("s2:"):
        rk, mid = rk[3:], db.get_meta("plex_machine_id_s2")
    if not mid or not rk:
        return None
    return (f"https://app.plex.tv/desktop/#!/server/{mid}/details?key=%2Flibrary%2Fmetadata%2F{rk}")


def shared_seerr_user():
    """Namnet på den gemensamma Seerr-användaren, eller "" om önskningar skickas i var och ens namn."""
    return SEERR_REQUEST_USER if SEERR_REQUEST_USER and request_backend() == "seerr" else ""


def request_mode():
    """watchlist eller seerr. Med en gemensam Seerr-användare skickas önskningar alltid direkt till Seerr."""
    return "seerr" if shared_seerr_user() else REQUEST_MODE


def request_backend():
    if SEERR_URL and SEERR_API_KEY:
        return "seerr"
    if RADARR_URL and RADARR_API_KEY:
        return "radarr"
    return "list"
