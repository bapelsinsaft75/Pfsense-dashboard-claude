"""Menyn Nytt: RSS-flöden (TORRENT_RSS_URL, TORRENT_RSS2_URL ...) ihopslagna till ett flöde.

* Bara administratörer och konton med behörigheten "torrent" ser flödet.
* Ladda ner: torrenten skickas till qBittorrent med kategorin radarr (film) eller sonarr (serie). När
  qBittorrent har tagit emot den läggs titeln till i Radarr/Sonarr (utan egen sökning), som sedan packar upp
  och flyttar in den i Plex när nedladdningen är klar.
* Flödenas adresser och nedladdningslänkar (de innehåller ofta en personlig nyckel) skickas aldrig till
  webbläsaren och skrivs inte i loggen. Webbläsaren ser bara ett id per inlägg.
"""
import asyncio
import email.utils
import hashlib
import logging
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET

import httpx

from . import accounts, arr, config, conncheck, db, plex

log = logging.getLogger("torrents")

TTL = 300                 # hämta flödena högst var 5:e minut
MAX_BYTES = 5_000_000     # största flöde/torrentfil som läses
_cache = {"at": 0, "items": [], "errors": []}
_lock = asyncio.Lock()


class TorrentError(Exception):
    pass


def configured():
    return bool(config.TORRENT_FEEDS)


# ---------- Tolka flödena ----------

def _local(tag):
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _text(el, name):
    for ch in el:
        if _local(ch.tag) == name:
            return (ch.text or "").strip()
    return ""


_EP = re.compile(r"\b[Ss](\d{1,2})[ ._-]?[Ee](\d{1,3})(?:[-Ee]+\d{1,3})*\b|\b(\d{1,2})x(\d{2})\b")
_SEASON = re.compile(r"\b[Ss](\d{1,2})\b|\bSeason[ ._-]?(\d{1,2})\b|\bS(\d{2})[ ._-]?-[ ._-]?S\d{2}\b|\bComplete[ ._-]Series\b", re.I)
_YEAR = re.compile(r"(?:^|[ ._(\[-])((?:19|20)\d{2})(?=$|[ ._)\]-])")
_TAGS = re.compile(r"(?:^|[ ._(\[-])(2160p|1080p|1080i|720p|576p|480p|4k|uhd|web[ ._-]?dl|webrip|web|bluray|blu[ ._-]?ray|"
                   r"bdrip|brrip|hdtv|dvdrip|remux|hdr|x264|x265|h[ ._]?264|h[ ._]?265|hevc|proper|repack|extended|"
                   r"multi|nordic|swesub|complete)(?=$|[ ._)\]-])", re.I)
_RES = re.compile(r"\b(2160p|1080p|720p|576p|480p)\b", re.I)
_SRC = re.compile(r"\b(web[ ._-]?dl|webrip|bluray|blu[ ._-]?ray|remux|hdtv|dvdrip|bdrip)\b", re.I)
_IMDB = re.compile(r"\b(tt\d{7,9})\b")
_SIZE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(TB|GB|MB|KB|TiB|GiB|MiB|KiB)\b", re.I)


def parse_name(raw):
    """Releasenamn -> {name, year, season, episode, quality}."""
    t = (raw or "").strip()
    cut = len(t)
    ep = _EP.search(t)
    season = _SEASON.search(t)
    year = None
    for m in (ep, season, _TAGS.search(t)):
        if m and m.start() > 0:
            cut = min(cut, m.start())
    # Utgivningsåret är det sista årtalet före kvalitet/avsnitt; ett årtal först i namnet hör till titeln
    # ("2012"), liksom tidigare årtal ("Blade Runner 2049 2017")
    years = [m for m in _YEAR.finditer(t) if 0 < m.start(1) < cut]
    if years:
        year = int(years[-1].group(1))
        cut = years[-1].start(1)
    name = re.sub(r"[._]+", " ", t[:cut]).strip(" -([")
    name = re.sub(r"\s{2,}", " ", name) or re.sub(r"[._]+", " ", t)
    s_no = e_no = None
    if ep:
        s_no, e_no = (int(ep.group(1)), int(ep.group(2))) if ep.group(1) else (int(ep.group(3)), int(ep.group(4)))
    elif season:
        g = next((x for x in season.groups() if x), None)
        s_no = int(g) if g and g.isdigit() else None
    res = _RES.search(t)
    src = _SRC.search(t)
    quality = " ".join(x for x in [res.group(1).lower() if res else None,
                                   re.sub(r"[ ._-]", "-", src.group(1)).upper().replace("BLU-RAY", "BLURAY") if src else None] if x)
    return {"name": name, "year": year, "season": s_no, "episode": e_no, "quality": quality or None,
            "tvish": bool(ep or season)}


def _size(v):
    try:
        n = int(float(v))
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


def _desc_seeders(desc):
    m = re.search(r"Seed(?:ers|s)?:\s*(\d+)", desc or "", re.I)
    return int(m.group(1)) if m else None


def _size_text(desc):
    m = _SIZE.search(desc or "")
    if not m:
        return None
    unit = m.group(2).lower()
    base = 1024 if "i" in unit else 1000
    mult = base ** {"k": 1, "m": 2, "g": 3, "t": 4}[unit[0]]
    return int(float(m.group(1).replace(",", ".")) * mult)


def _kind(attrs, cats, parsed):
    """film eller serie: kategori i flödet i första hand, annars namnet (S01E02, Season 1 ...)."""
    for c in [attrs.get("category")] + cats:
        c = (c or "").strip().lower()
        if not c:
            continue
        if c.isdigit():
            n = int(c)
            if 5000 <= n < 6000:
                return "tv"
            if 2000 <= n < 3000:
                return "movie"
            continue
        if re.search(r"\b(tv|serie|series|episode|avsnitt|show)", c):
            return "tv"
        if re.search(r"\b(movie|film|movies)", c):
            return "movie"
    return "tv" if parsed["tvish"] else "movie"


def _parse_feed(data, feed):
    try:
        root = ET.fromstring(data)
    except ET.ParseError as ex:
        # Vanligt i trackerflöden: "&passkey=" utan &amp; – laga och försök igen
        fixed = re.sub(rb"&(?!(?:[A-Za-z][A-Za-z0-9]{1,31}|#[0-9]{1,7}|#x[0-9A-Fa-f]{1,6});)", b"&amp;", data)
        try:
            root = ET.fromstring(fixed)
        except ET.ParseError:
            raise TorrentError(f"{feed['name']}: flödet gick inte att läsa ({ex}).") from None
    out = []
    for it in root.iter():
        tag = _local(it.tag)
        if tag not in ("item", "entry"):
            continue
        title = _text(it, "title")
        if not title:
            continue
        attrs, cats, enclosure, enc_len, links = {}, [], None, None, []
        for ch in it:
            n = _local(ch.tag)
            if n == "attr" and ch.get("name"):
                attrs.setdefault(ch.get("name").lower(), ch.get("value"))
            elif n == "category":
                cats.append((ch.text or ch.get("term") or "").strip())
            elif n == "enclosure" and ch.get("url"):
                enclosure, enc_len = ch.get("url"), ch.get("length")
            elif n == "link":
                href = ch.get("href") or (ch.text or "").strip()
                if href:
                    links.append((ch.get("rel") or "", href))
        link = next((h for rel, h in links if rel == "enclosure"), None) or next((h for rel, h in links if rel in ("", "alternate")), None)
        desc = _text(it, "description") or _text(it, "summary") or _text(it, "content")
        comments = _text(it, "comments")
        guid = _text(it, "guid") or _text(it, "id") or link or title
        magnet = attrs.get("magneturl") or (link if link and link.startswith("magnet:") else None)
        dl = magnet or enclosure or link
        if not dl:
            continue
        pub = _text(it, "pubdate") or _text(it, "published") or _text(it, "updated")
        ts = None
        if pub:
            try:
                ts = int(email.utils.parsedate_to_datetime(pub).timestamp())
            except (TypeError, ValueError):
                try:
                    from datetime import datetime
                    ts = int(datetime.fromisoformat(pub.replace("Z", "+00:00")).timestamp())
                except ValueError:
                    ts = None
        imdb = attrs.get("imdb") or attrs.get("imdbid")
        if imdb and imdb.isdigit():
            imdb = "tt" + imdb.zfill(7)
        if not imdb:
            m = _IMDB.search(" ".join([desc, comments, link or "", title]))
            imdb = m.group(1) if m else None
        m = re.search(r"(?:Kategori|Category):\s*(.*?)\s*(?:Storlek:|Size:|Seeders:|$)", desc or "", re.I)
        if m and m.group(1):
            cats.append(m.group(1))
        parsed = parse_name(title)
        out.append({
            "id": hashlib.sha1(f"{feed['id']}|{guid}".encode()).hexdigest()[:16],
            "feed": feed["id"], "source": feed["name"], "raw": title, "at": ts,
            "size": _size(attrs.get("size")) or _size(enc_len) or _size_text(desc),
            "seeders": _size(attrs.get("seeders")) or _desc_seeders(desc), "imdb": imdb, "kind": feed.get("kind") or _kind(attrs, cats, parsed),
            "infohash": (attrs.get("infohash") or "").lower() or None,
            "_dl": dl, **parsed,
        })
    return out


async def _fetch(c, feed):
    r = await c.get(feed["url"], headers={"Accept": "application/rss+xml, application/xml, text/xml, */*"})
    if r.status_code != 200:
        raise TorrentError(f"{feed['name']}: svarade {r.status_code}.")
    if len(r.content) > MAX_BYTES:
        raise TorrentError(f"{feed['name']}: flödet är för stort.")
    return _parse_feed(r.content, feed)


async def items(force=False):
    """Alla inlägg från flödena, nyast först. ({items}, [fel])."""
    async with _lock:
        if not force and _cache["items"] and time.time() - _cache["at"] < TTL:
            return _cache["items"], _cache["errors"]
        if force and time.time() - _cache["at"] < 20:
            return _cache["items"], _cache["errors"]
        errors, all_items = [], []
        async with httpx.AsyncClient(timeout=25, follow_redirects=True) as c:
            res = await asyncio.gather(*(_fetch(c, f) for f in config.TORRENT_FEEDS), return_exceptions=True)
        for f, r in zip(config.TORRENT_FEEDS, res):
            if isinstance(r, Exception):
                msg = str(r) if isinstance(r, TorrentError) else f"{f['name']}: kunde inte hämtas ({type(r).__name__})."
                errors.append(msg)
                log.info("Torrentflöde %s: %s", f["name"], msg)
            else:
                all_items += r
        # Samma release i båda flödena visas en gång
        # (men inlägget minns alla flöden det finns i, så att filtret på källa visar hela flödet)
        seen, merged = {}, []
        for it in sorted(all_items, key=lambda x: -(x["at"] or 0)):
            key = it["infohash"] or re.sub(r"[^a-z0-9]", "", it["raw"].lower())
            first = seen.get(key)
            if first is not None:
                if it["source"] not in first["sources"]:
                    first["sources"].append(it["source"])
                    first["source_at"][it["source"]] = it["at"]
                continue
            it["sources"] = [it["source"]]
            it["source_at"] = {it["source"]: it["at"]}
            seen[key] = it
            merged.append(it)
        if merged or not _cache["items"]:
            _cache.update(items=merged, at=time.time())
        _cache["errors"] = errors
        return _cache["items"], errors


# ---------- Koppling till titlar på sidan ----------

def _matches(rows):
    """Lokala titlar (affisch, länk, finns i Plex) för inläggen, via IMDb-id eller namn + år."""
    conn = db.connect()
    imdbs = sorted({r["imdb"] for r in rows if r.get("imdb")})
    by_imdb = {}
    if imdbs:
        for m in conn.execute(f"SELECT id, imdb_id, title, year, poster_path, media_type FROM movies WHERE imdb_id IN "
                              f"({','.join('?' * len(imdbs))})", imdbs):
            by_imdb[m["imdb_id"]] = m
    names = sorted({r["name"].lower() for r in rows if r.get("name")})
    by_name = {}
    for i in range(0, len(names), 400):
        part = names[i:i + 400]
        for m in conn.execute(f"""SELECT id, imdb_id, title, original_title, year, poster_path, media_type, popularity
                FROM movies WHERE lower(title) IN ({','.join('?' * len(part))})
                OR lower(original_title) IN ({','.join('?' * len(part))})""", part + part):
            for key in {(m["title"] or "").lower(), (m["original_title"] or "").lower()}:
                if key:
                    by_name.setdefault((key, m["media_type"] or "movie"), []).append(m)
    in_plex = {r[0] for r in conn.execute("SELECT tmdb_id FROM plex_library")}
    out = {}
    for r in rows:
        m = by_imdb.get(r.get("imdb"))
        if not m:
            cands = by_name.get((r["name"].lower(), r["kind"]), [])
            if r["kind"] == "movie" and r.get("year"):
                cands = [x for x in cands if x["year"] and abs(x["year"] - r["year"]) <= 1]
            m = max(cands, key=lambda x: x["popularity"] or 0) if cands else None
        if not m:
            hit = conn.execute("SELECT tmdb_id, media FROM tmdb_find WHERE ext_key=?", (_find_key(r),)).fetchone()
            if not hit and r.get("imdb"):
                hit = conn.execute("SELECT tmdb_id, media FROM tmdb_find WHERE ext_key=?", ("imdb:" + r["imdb"],)).fetchone()
            if hit and hit["tmdb_id"]:
                mid = hit["tmdb_id"] + (db.TV_OFFSET if hit["media"] == "tv" else 0)
                m = conn.execute("SELECT id, imdb_id, title, year, poster_path, media_type FROM movies WHERE id=?", (mid,)).fetchone()
        if m:
            out[r["id"]] = m
    return out, in_plex


# ---------- Titlar som inte finns på sidan: slå upp på TMDB i bakgrunden ----------

_resolve = {"tried": {}, "running": False}
RETRY_AFTER = 6 * 3600


def _find_key(r):
    from .tmdb_import import _norm_title
    return "tor:%s:%s:%s" % (r.get("kind") or "movie", _norm_title(r.get("name")), r.get("year") or "")


def queue_lookup(rows):
    """Startar uppslag för inlägg utan lokal titel. True om något letas upp just nu."""
    from . import bg, tmdb_import
    if not tmdb_import.configured():
        return False
    now = time.time()
    todo = [r for r in rows if r.get("name") and now - _resolve["tried"].get(_find_key(r), 0) > RETRY_AFTER][:60]
    if todo and not _resolve["running"]:
        for r in todo:
            _resolve["tried"][_find_key(r)] = now
        _resolve["running"] = True

        async def run():
            try:
                await bg.run_isolated(_lookup, todo)
            except Exception:  # noqa: BLE001
                log.exception("Torrents: TMDB-uppslag misslyckades")
            finally:
                _resolve["running"] = False
        bg.spawn(run())
    return _resolve["running"]


def _queries(name):
    """Sökord att pröva i tur och ordning: namnet, med apostrof (Devils -> Devil's) och kortare (utan undertitel)."""
    words = name.split()
    out = [name]
    for i, w in enumerate(words):
        if len(w) > 3 and w.lower().endswith("s") and not w.lower().endswith("ss"):
            out.append(" ".join(words[:i] + [w[:-1] + "'s"] + words[i + 1:]))
    for n in range(len(words) - 1, 1, -1):
        out.append(" ".join(words[:n]))
    return list(dict.fromkeys(out))[:8]


async def _search(t, r, norm):
    tv = r.get("kind") == "tv"
    media = "tv" if tv else "movie"
    want, year = norm(r["name"]), r.get("year")
    for i, q in enumerate(_queries(r["name"])):
        params = {"query": q, "include_adult": "false"}
        if year:
            params["first_air_date_year" if tv else "year"] = year
        d = await t.get("/search/tv" if tv else "/search/movie", **params)
        res = (d or {}).get("results") or []
        for x in res[:8]:
            names = {norm(x.get("name") or x.get("title")), norm(x.get("original_name") or x.get("original_title"))} - {""}
            y = (x.get("first_air_date") or x.get("release_date") or "")[:4]
            year_ok = not year or (y.isdigit() and abs(int(y) - year) <= 1)
            if want in names and year_ok:
                return x["id"], media
            # Kortare sökning: titeln på TMDB måste vara början på releasenamnet och året stämma exakt
            if i > 0 and year and y == str(year) and any(len(n) >= 5 and want.startswith(n) for n in names):
                return x["id"], media
        if i == 0 and year and len(res) == 1:        # unik träff på hela namnet + år
            return res[0]["id"], media
    return None, None


async def _lookup(rows):
    from . import tmdb_import
    norm = tmdb_import._norm_title
    conn = db.connect()
    t = tmdb_import.Tmdb()
    movies, shows = [], []
    try:
        async def one(r):
            key = _find_key(r)
            row = conn.execute("SELECT tmdb_id, media FROM tmdb_find WHERE ext_key=?", (key,)).fetchone()
            if row and row["tmdb_id"]:          # utan träff: pröva igen (nya titlar läggs till på TMDB efter hand)
                return row["tmdb_id"], row["media"]
            tid, media = None, None
            if r.get("imdb"):
                tid, media = await tmdb_import.find_by_external(t, "imdb", r["imdb"])
            if not tid:
                tid, media = await _search(t, r, norm)
            conn.execute("INSERT OR REPLACE INTO tmdb_find(ext_key,tmdb_id,media) VALUES(?,?,?)", (key, tid, media))
            return tid, media
        for i in range(0, len(rows), 10):
            for res in await asyncio.gather(*(one(r) for r in rows[i:i + 10]), return_exceptions=True):
                if isinstance(res, tuple) and res[0]:
                    (shows if res[1] == "tv" else movies).append(res[0])
            conn.commit()
    finally:
        await t.close()
    have = {x[0] for x in conn.execute("SELECT id FROM movies WHERE id IN (%s)" % ",".join(
        str(i) for i in movies + [s + db.TV_OFFSET for s in shows]))} if movies or shows else set()
    need_m = [i for i in dict.fromkeys(movies) if i not in have]
    need_s = [i for i in dict.fromkeys(shows) if i + db.TV_OFFSET not in have]
    if need_m or need_s:
        await tmdb_import.import_titles(need_m, need_s)
    log.info("Torrents: slog upp %d titlar på TMDB (%d nya filmer, %d nya serier)", len(rows), len(need_m), len(need_s))


def imdb_url(it):
    if it.get("imdb"):
        return f"https://www.imdb.com/title/{it['imdb']}/"
    q = it["name"] + (f" {it['year']}" if it.get("year") else "")
    return "https://www.imdb.com/find/?" + urllib.parse.urlencode(
        {"q": q, "s": "tt", "ttype": "tv" if it["kind"] == "tv" else "ft"})


def public(rows, user_row):
    """Det webbläsaren får se (inga länkar till flödena eller nedladdningarna)."""
    from .serializers import poster_url
    match, in_plex = _matches(rows)
    conn = db.connect()
    grabs = {}
    ids = [r["id"] for r in rows]
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        for g in conn.execute(f"""SELECT g.*, u.username FROM torrent_grabs g LEFT JOIN users u ON u.id=g.user_id
                                  WHERE g.item_id IN ({','.join('?' * len(part))})""", part):
            grabs[g["item_id"]] = g
    out = []
    for r in rows:
        m = match.get(r["id"])
        g = grabs.get(r["id"])
        imdb = r.get("imdb") or (m["imdb_id"] if m and m["imdb_id"] else None)
        it = {**r, "imdb": imdb}
        out.append({
            "id": r["id"], "raw": r["raw"], "name": (m["title"] if m else r["name"]), "year": r.get("year") or (m["year"] if m else None),
            "kind": r["kind"], "season": r.get("season"), "episode": r.get("episode"), "quality": r.get("quality"),
            "size": r.get("size"), "seeders": r.get("seeders"), "at": r.get("at"), "source": r["source"],
            "sources": r.get("sources") or [r["source"]], "source_at": r.get("source_at") or {r["source"]: r.get("at")},
            "imdb_url": imdb_url(it), "imdb_exact": bool(imdb),
            "url": f"/{'tv' if (m and (m['media_type'] or 'movie') == 'tv') else 'movies'}/{m['id']}" if m else None,
            "poster_url": poster_url(m["poster_path"], "w185") if m and m["poster_path"] else None,
            "in_plex": bool(m and m["id"] in in_plex),
            "grab": {"status": g["status"], "at": g["created_at"],
                     "detail": g["detail"] if user_row["is_admin"] or g["user_id"] == user_row["id"] else None,
                     "by": g["username"] if user_row["is_admin"] else ("du" if g["user_id"] == user_row["id"] else None)}
            if g else None,
        })
    return out


# ---------- Ladda ner ----------

def _bskip(data, i):
    """Index efter bencode-värdet som börjar på i."""
    ch = data[i:i + 1]
    if ch == b"i":
        return data.index(b"e", i) + 1
    if ch in (b"l", b"d"):
        i += 1
        while data[i:i + 1] != b"e":
            i = _bskip(data, i)
        return i + 1
    colon = data.index(b":", i)
    return colon + 1 + int(data[i:colon])


def _bdecode_info_hash(data):
    """SHA1 av info-delen i en .torrent (bencode) = torrentens hash i qBittorrent."""
    try:
        if data[:1] != b"d":
            return None
        i = 1
        while data[i:i + 1] != b"e":
            key_end = _bskip(data, i)
            colon = data.index(b":", i)
            key = data[colon + 1:key_end]
            val_end = _bskip(data, key_end)
            if key == b"info":
                return hashlib.sha1(data[key_end:val_end]).hexdigest()
            i = val_end
    except (ValueError, IndexError, RecursionError):
        return None
    return None


def _magnet_hash(magnet):
    m = re.search(r"xt=urn:btih:([0-9a-fA-F]{40}|[A-Z2-7a-z]{32})", magnet or "")
    if not m:
        return None
    h = m.group(1)
    if len(h) == 32:
        import base64
        h = base64.b32decode(h.upper()).hex()
    return h.lower()


def _qbit():
    qs = [q for q in config.QBITTORRENTS if q["url"]]
    if config.TORRENT_QBITTORRENT:
        qs = [q for q in qs if q["id"] == config.TORRENT_QBITTORRENT] or qs
    if not qs:
        raise TorrentError("qBittorrent är inte inställt.")
    return qs[0]


async def _to_qbit(it, category):
    """Skickar torrenten till qBittorrent. Returnerar hash (eller None om den inte gick att räkna ut)."""
    q = _qbit()
    dl = it["_dl"]
    torrent, h = None, it.get("infohash")
    if dl.startswith("magnet:"):
        h = h or _magnet_hash(dl)
    else:
        # Torrentfilen hämtas här (länken kräver ofta flödets nyckel) och skickas som fil till qBittorrent
        try:
            async with httpx.AsyncClient(timeout=30, follow_redirects=False) as c:
                r = await c.get(dl)
                hops = 0
                while r.status_code in (301, 302, 303, 307, 308) and hops < 5:
                    loc = r.headers.get("location") or ""
                    if loc.startswith("magnet:"):
                        dl, h = loc, h or _magnet_hash(loc)
                        break
                    r = await c.get(urllib.parse.urljoin(str(r.url), loc))
                    hops += 1
                if not dl.startswith("magnet:") and r.status_code == 200 and r.content[:1] == b"d" \
                        and len(r.content) <= MAX_BYTES:
                    torrent = r.content
                    h = _bdecode_info_hash(torrent) or h
        except httpx.HTTPError as ex:
            log.info("Torrentfilen kunde inte hämtas (%s) – qBittorrent får hämta länken själv", type(ex).__name__)
    async with plex.lan_client(timeout=30) as c:
        okk, sid, why = await conncheck.qbit_login(c, q)
        if not okk:
            raise TorrentError((why or {}).get("message") or "Kunde inte logga in i qBittorrent.")
        hdr = {"Referer": q["url"], "Origin": q["url"]}
        # Kategorin skapas om den saknas (409 = finns redan)
        await c.post(f"{q['url']}/api/v2/torrents/createCategory", data={"category": category, "savePath": ""},
                     cookies=sid, headers=hdr)
        data = {"category": category}
        files = None
        if torrent:
            files = {"torrents": ("release.torrent", torrent, "application/x-bittorrent")}
        else:
            data["urls"] = dl
        r = await c.post(f"{q['url']}/api/v2/torrents/add", data=data, files=files, cookies=sid, headers=hdr)
        if r.status_code != 200 or (r.text or "").strip().lower().startswith("fail"):
            raise TorrentError(f"qBittorrent tog inte emot torrenten ({r.status_code} {(r.text or '').strip()[:60]}).")
        if not h:
            return None
        # Vänta tills qBittorrent har lagt in den (och börjat)
        for _ in range(10):
            s = await c.get(f"{q['url']}/api/v2/torrents/info", params={"hashes": h}, cookies=sid, headers=hdr)
            if s.status_code == 200 and s.json():
                st = s.json()[0].get("state") or ""
                if st in ("error", "missingFiles"):
                    raise TorrentError("qBittorrent kunde inte starta nedladdningen.")
                return h
            await asyncio.sleep(1)
        raise TorrentError("qBittorrent tog emot torrenten men den syns inte i listan. Titta i qBittorrent.")


async def download(item_id, user_row):
    """Ladda ner ett inlägg: qBittorrent (kategori radarr/sonarr) och sedan Radarr/Sonarr. -> (ok, text)."""
    rows, _err = await items()
    it = next((x for x in rows if x["id"] == item_id), None)
    if not it:
        rows, _err = await items(force=True)
        it = next((x for x in rows if x["id"] == item_id), None)
    if not it:
        return False, "Inlägget finns inte längre i flödet."
    conn = db.connect()
    prev = conn.execute("SELECT status FROM torrent_grabs WHERE item_id=?", (item_id,)).fetchone()
    if prev and prev["status"] in ("sent", "done"):
        return False, "Den här har redan skickats för nedladdning."
    media = it["kind"]
    category = config.TORRENT_CATEGORY_TV if media == "tv" else config.TORRENT_CATEGORY_MOVIES
    now = int(time.time())
    try:
        h = await _to_qbit(it, category)
    except (TorrentError, httpx.HTTPError) as ex:
        msg = str(ex) if isinstance(ex, TorrentError) else "qBittorrent kunde inte nås."
        conn.execute("INSERT OR REPLACE INTO torrent_grabs(item_id,user_id,title,kind,status,detail,created_at) "
                     "VALUES(?,?,?,?,?,?,?)", (item_id, user_row["id"], it["raw"], media, "failed", msg, now))
        conn.commit()
        log.warning("Nedladdning av %s misslyckades: %s", it["raw"], msg)
        return False, msg
    parts = [f"Skickad till qBittorrent ({category})"]
    arr_kind = arr_id = None
    try:
        arr_kind, arr_id, d = await arr.ensure_for_download(media, it["name"], it.get("year"), it.get("imdb"))
        parts.append(d)
    except (arr.ArrError, httpx.HTTPError, ValueError) as ex:
        name = arr.NAMES[arr.kind_for(media)]
        parts.append(f"men kunde inte läggas till i {name}: {ex if isinstance(ex, arr.ArrError) else 'svarade inte'}. "
                     f"Lägg till den i {name} för hand så packas den upp")
    detail = " · ".join(parts)
    conn.execute("""INSERT OR REPLACE INTO torrent_grabs(item_id,user_id,title,kind,qbit_hash,arr_kind,arr_id,status,
                    detail,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                 (item_id, user_row["id"], it["raw"], media, h, arr_kind, arr_id, "sent", detail, now))
    conn.commit()
    log.info("%s laddade ner %s (%s) via menyn Nytt", user_row["username"], it["raw"], category)
    return True, detail


# ---------- Status för nedladdningar (visas under Önskemål) ----------

STEPS = [("sent", "Skickad"), ("download", "Laddas ner"), ("unpack", "Packas upp"), ("plex", "I Plex")]
_arr_cache = {}      # item_id -> (tid, (imported, queue_state, meddelanden))


async def _arr_check(g, p, h):
    """Radarr/Sonarr: (inlagd i biblioteket, läge i kön, varningar). Cachas 30 s per nedladdning."""
    hit = _arr_cache.get(g["item_id"])
    if hit and time.time() - hit[0] < 30:
        return hit[1]
    kind = g["arr_kind"]
    res = (False, None, [])
    if kind and g["arr_id"] and arr.configured(kind):
        try:
            async with plex._lan_client() as c:
                if kind == "radarr":
                    item = await arr._get(c, kind, f"/api/v3/movie/{int(g['arr_id'])}")
                    imported = bool(item.get("hasFile"))
                    queue = await arr._get(c, kind, "/api/v3/queue/details", movieId=int(g["arr_id"]))
                else:
                    eps = await arr._get(c, kind, "/api/v3/episode", seriesId=int(g["arr_id"]))
                    season = p.get("season")
                    if season is not None:
                        eps = [e for e in eps if e.get("seasonNumber") == season]
                    if p.get("episode") is not None:
                        eps = [e for e in eps if e.get("episodeNumber") == p["episode"]]
                    else:                              # hel säsong: avsnitt som har sänts
                        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                        eps = [e for e in eps if (e.get("airDateUtc") or "9") <= now] or eps
                    imported = bool(eps) and all(e.get("hasFile") for e in eps)
                    queue = await arr._get(c, kind, "/api/v3/queue/details", seriesId=int(g["arr_id"]))
            state, msgs = None, []
            for d in queue or []:
                if h and str(d.get("downloadId") or "").lower() == h:
                    state = d.get("trackedDownloadState") or "downloading"
                    if (d.get("trackedDownloadStatus") or "").lower() in ("warning", "error"):
                        state = "warning"
                        for sm in d.get("statusMessages") or []:
                            msgs += [m for m in (sm.get("messages") or []) if m][:2]
                    break
            res = (imported, state, msgs[:3])
        except (httpx.HTTPError, ValueError, TypeError, arr.ArrError) as ex:
            log.info("Status från %s: %s", arr.NAMES.get(kind, kind), ex)
            res = (False, "unreachable", [])
    _arr_cache[g["item_id"]] = (time.time(), res)
    return res


def _norm(t):
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(t or "").lower()).split())


async def grab_status(user_row):
    """Nedladdningar från Torrents de senaste 30 dagarna med steg och förlopp. Admin ser alla, andra sina egna."""
    from . import requests_view
    from .serializers import poster_url
    conn = db.connect()
    since = int(time.time()) - 30 * 86400
    # Andra än admin ser sina egna och de som admin visat för dem ("Visa för …")
    sql = ("SELECT g.*, u.username FROM torrent_grabs g LEFT JOIN users u ON u.id=g.user_id "
           "WHERE g.created_at>=?" + ("" if user_row["is_admin"] else
                                     " AND (g.user_id=? OR g.item_id IN (SELECT substr(item_key, 6) FROM request_shares "
                                     "WHERE item_key LIKE 'grab:%' AND user_id=?))") +
           " ORDER BY g.created_at DESC LIMIT 60")
    grabs = conn.execute(sql, (since,) if user_row["is_admin"] else (since, user_row["id"], user_row["id"])).fetchall()
    tors = await requests_view._qbit_torrents() if grabs else {}
    reports = {}
    if grabs:
        ids = [g["item_id"] for g in grabs]
        for r in conn.execute("SELECT grab_id, status, reply, created_at FROM messages WHERE grab_id IN (%s) ORDER BY created_at"
                              % ",".join("?" * len(ids)), ids):
            reports[r["grab_id"]] = {"status": r["status"] or "open", "reply": r["reply"], "at": r["created_at"]}
    by_name = {_norm(t.get("name")): t for t in tors.values()}
    rows = []
    for g in grabs:
        p = parse_name(g["title"] or "")
        rows.append({"id": g["item_id"], "name": p["name"] or g["title"], "year": p.get("year"),
                     "kind": g["kind"] or "movie", "imdb": None})
    match, in_plex = await asyncio.to_thread(_matches, rows) if rows else ({}, set())
    lids = {m["id"] for m in match.values() if m and m["id"] in in_plex}
    pinfo = requests_view._plex_info(conn, lids) if lids else {}
    shares = {}
    if grabs and user_row["is_admin"]:
        for r in conn.execute("""SELECT s.item_key, u.id, u.username FROM request_shares s JOIN users u ON u.id=s.user_id
                                 WHERE s.item_key IN (%s) ORDER BY LOWER(u.username)""" % ",".join("?" * len(grabs)),
                              ["grab:" + g["item_id"] for g in grabs]):
            shares.setdefault(r[0][5:], []).append({"id": r[1], "name": r[2]})
    local_user = accounts.is_local(user_row)
    sname = await requests_view.server_name() if pinfo else None
    out = []
    for g, r in zip(grabs, rows):
        p = parse_name(g["title"] or "")
        m = match.get(g["item_id"])
        own = g["user_id"] == user_row["id"]
        S = {k: {"key": k, "label": lab, "state": "todo"} for k, lab in STEPS}
        S["sent"]["state"] = "done"
        dl, text, status, msgs = None, "", "active", []
        name = arr.NAMES.get(g["arr_kind"] or arr.kind_for(r["kind"]), "Radarr")
        if g["status"] == "failed":
            S["sent"]["state"] = "failed"
            status, text = "problem", "Kunde inte skickas till qBittorrent"
        elif g["status"] == "done":
            for k in S:
                S[k]["state"] = "done"
            status, text = "done", "Finns i Plex"
        else:
            h = (g["qbit_hash"] or "").lower()
            t = tors.get(h) if h else None
            if not t:
                t = by_name.get(_norm(g["title"]))
                if t:
                    h = (t.get("hash") or "").lower()
            if t:
                prog = t.get("progress") or 0
                dl = {"pct": min(100, int(prog * 100)), "speed": t.get("dlspeed") or 0,
                      "eta": t.get("eta") if prog < 1 and (t.get("eta") or 0) < 8640000 else None,
                      "seeds": t.get("num_seeds"), "state": t.get("state"),
                      "client": t.get("_client") if user_row["is_admin"] else None}
            if t and (t.get("progress") or 0) < 1:
                S["download"]["state"] = "current"
                text = requests_view.QBIT_STATES.get(t.get("state"), "Laddar ner")
                if t.get("state") in ("error", "missingFiles"):
                    S["download"]["state"], status = "failed", "problem"
            else:
                imported, qstate, msgs = await _arr_check(g, p, h)
                S["download"]["state"] = "done" if (t or imported or qstate) else "todo"
                if imported:
                    S["unpack"]["state"] = "done"
                    if m and m["id"] in in_plex:
                        for k in S:
                            S[k]["state"] = "done"
                        status, text = "done", "Finns i Plex"
                        conn.execute("UPDATE torrent_grabs SET status='done' WHERE item_id=?", (g["item_id"],))
                        # Felanmälan löser sig själv när filmen/serien finns i Plex
                        conn.execute("UPDATE messages SET status='fixed', reply_seen=0 WHERE grab_id=? AND COALESCE(status,'open')='open'",
                                     (g["item_id"],))
                        conn.commit()
                    else:
                        S["plex"]["state"] = "current"
                        text = f"Klar i {name} – väntar på att Plex hittar den"
                elif qstate == "warning":
                    S["unpack"]["state"], status = "failed", "problem"
                    text = f"{name} kan inte packa upp den av sig själv"
                elif qstate in ("importPending", "importing"):
                    S["unpack"]["state"] = "current"
                    text = f"{name} packar upp och flyttar in den"
                elif qstate == "unreachable":
                    S["unpack"]["state"] = "current"
                    text = f"Nedladdad – {name} svarar inte just nu"
                elif not g["arr_id"]:
                    S["unpack"]["state"], status = "failed", "problem"
                    text = f"Nedladdad men finns inte i {name} – lägg till den där för hand"
                elif t:
                    S["unpack"]["state"] = "current"
                    text = f"Nedladdad – väntar på att {name} hämtar den"
                else:
                    S["download"]["state"], status = "failed", "problem"
                    text = "Finns inte längre i qBittorrent"
        out.append({
            "id": g["item_id"], "name": (m["title"] if m else r["name"]), "year": r["year"], "kind": r["kind"],
            "season": p.get("season"), "episode": p.get("episode"), "quality": p.get("quality"),
            "raw": g["title"] if user_row["is_admin"] else None,
            "at": g["created_at"], "by": g["username"] if user_row["is_admin"] else ("du" if own else None),
            "url": f"/{'tv' if (m['media_type'] or 'movie') == 'tv' else 'movies'}/{m['id']}" if m else None,
            "poster_url": poster_url(m["poster_path"], "w185") if m and m["poster_path"] else None,
            "steps": list(S.values()), "status": status, "text": text, "download": dl,
            "movie_id": m["id"] if m and r["kind"] == "movie" else None,
            "detail": (g["detail"] if g["status"] == "failed" else None) if (user_row["is_admin"] or own) else None,
            "messages": msgs if user_row["is_admin"] else [],
            "report": reports.get(g["item_id"]),
            "can_report": status != "done" and (own or bool(user_row["is_admin"])),
            "lid": m["id"] if m else None,
            "mine": own,
            "deletable": own or bool(user_row["is_admin"]),
            "shared_with": shares.get(g["item_id"], []) if user_row["is_admin"] else [],
            "plex": ({"server": sname,
                      "library": pinfo[m["id"]].get("library"), "rating_key": pinfo[m["id"]].get("rk"),
                      "at": pinfo[m["id"]].get("at"),
                      "open_url": None if local_user else config.plex_web_url(pinfo[m["id"]].get("rk"))}
                     if m and m["id"] in pinfo and status == "done" else None),
        })
    return out


def grab_report_title(g):
    """Namn (och film-id) att visa i felanmälan för en nedladdning."""
    p = parse_name(g["title"] or "")
    row = {"id": g["item_id"], "name": p["name"] or g["title"], "year": p.get("year"), "kind": g["kind"] or "movie", "imdb": None}
    match, _ = _matches([row])
    m = match.get(g["item_id"])
    name = m["title"] if m else row["name"]
    ep = ""
    if p.get("season") is not None:
        ep = " S%02d" % p["season"] + ("E%02d" % p["episode"] if p.get("episode") is not None else "")
    return name + (f" ({row['year']})" if row["year"] and not ep else "") + ep, (m["id"] if m else None)
