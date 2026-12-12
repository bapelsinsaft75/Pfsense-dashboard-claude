"""Radarr (filmer) och Sonarr (serier): önskningar från e-postkonton och deras status.

Används när ett e-postkonto önskar något. Plex-konton går som tidigare via Plex-watchlist/Seerr.
Både Radarr 5+ och Sonarr 4+ använder API v3.
"""
import time

import httpx

from . import config, db, plex, tmdb_import

NAMES = {"radarr": "Radarr", "sonarr": "Sonarr"}


class ArrError(Exception):
    pass


def kind_for(media):
    return "sonarr" if media == "tv" else "radarr"


def cfg(kind):
    """Inställningar för Radarr/Sonarr. Mapp och kvalitetsprofil som valts under Anslutningar går före mallens värden."""
    if kind == "sonarr":
        c = {"url": config.SONARR_URL, "key": config.SONARR_API_KEY, "root": config.SONARR_ROOT_FOLDER,
             "profile": config.SONARR_QUALITY_PROFILE, "name": "Sonarr"}
    else:
        c = {"url": config.RADARR_URL, "key": config.RADARR_API_KEY, "root": config.RADARR_ROOT_FOLDER,
             "profile": config.RADARR_QUALITY_PROFILE, "name": "Radarr"}
    c["root"] = db.get_meta(f"{kind}_root_folder") or c["root"]
    c["profile"] = db.get_meta(f"{kind}_quality_profile") or c["profile"]
    return c


async def options(kind):
    """Mappar (Root Folders) och kvalitetsprofiler som finns i Radarr/Sonarr, och vilka som används nu."""
    if not configured(kind):
        raise ArrError(f"{NAMES[kind]} är inte inställt.")
    async with plex._lan_client() as c:
        folders = await _get(c, kind, "/api/v3/rootfolder")
        profiles = await _get(c, kind, "/api/v3/qualityprofile")
        try:
            prof, root = await profile_and_root(c, kind)
        except ArrError:
            prof, root = None, None
    return {"root_folders": [{"path": f["path"], "free": f.get("freeSpace"), "accessible": f.get("accessible", True)}
                             for f in folders],
            "profiles": [{"id": p["id"], "name": p["name"]} for p in profiles],
            "current": {"root": root["path"] if root else None, "profile": prof["id"] if prof else None},
            "saved": {"root": db.get_meta(f"{kind}_root_folder"), "profile": db.get_meta(f"{kind}_quality_profile")}}


def save_options(kind, root, profile):
    db.set_meta(f"{kind}_root_folder", (root or "").strip())
    db.set_meta(f"{kind}_quality_profile", str(profile or "").strip())


def configured(kind):
    c = cfg(kind)
    return bool(c["url"] and c["key"])


def _h(kind):
    return {"X-Api-Key": cfg(kind)["key"], "Accept": "application/json"}


async def _get(c, kind, path, **params):
    r = await c.get(f"{cfg(kind)['url']}{path}", params=params or None, headers=_h(kind))
    if r.status_code in (401, 403):
        raise ArrError(f"{NAMES[kind]} godkänner inte API-nyckeln.")
    r.raise_for_status()
    return r.json()


async def profile_and_root(c, kind):
    """Kvalitetsprofil (id) och mapp att lägga till i: från inställningarna, annars den första som finns."""
    conf = cfg(kind)
    profiles = await _get(c, kind, "/api/v3/qualityprofile")
    want = (conf["profile"] or "").strip()
    prof = next((p for p in profiles if want and (str(p["id"]) == want or p["name"].lower() == want.lower())), None)
    if want and not prof:
        raise ArrError(f"Kvalitetsprofilen \"{want}\" finns inte i {conf['name']}.")
    prof = prof or (profiles[0] if profiles else None)
    folders = await _get(c, kind, "/api/v3/rootfolder")
    want_root = (conf["root"] or "").strip().rstrip("/")
    root = next((f for f in folders if want_root and f["path"].rstrip("/") == want_root), None)
    if want_root and not root:
        raise ArrError(f"Mappen \"{want_root}\" finns inte i {conf['name']} (Settings → Media Management → Root Folders).")
    root = root or (folders[0] if folders else None)
    if not prof or not root:
        raise ArrError(f"{conf['name']} saknar kvalitetsprofil eller mapp.")
    return prof, root


async def _tvdb_id(tmdb_tv_id):
    row = db.connect().execute("SELECT ext_key FROM tmdb_find WHERE tmdb_id=? AND media='tv' AND ext_key LIKE 'tvdb:%'",
                               (tmdb_tv_id,)).fetchone()
    if row:
        return int(row["ext_key"].split(":", 1)[1])
    t = tmdb_import.Tmdb()
    try:
        d = await t.get(f"/tv/{tmdb_tv_id}/external_ids")
    finally:
        await t.close()
    return (d or {}).get("tvdb_id")


async def add(movie_row):
    """Lägger till filmen i Radarr eller serien i Sonarr och startar sökning.
    Returnerar (kind, arr_id, detalj). Kastar ArrError vid fel."""
    is_tv = (movie_row["media_type"] or "movie") == "tv"
    kind = "sonarr" if is_tv else "radarr"
    name = NAMES[kind]
    if not configured(kind):
        raise ArrError(f"{name} är inte inställt – be administratören fylla i {kind.upper()}_URL och {kind.upper()}_API_KEY.")
    tmdb_id = movie_row["id"] - db.TV_OFFSET if is_tv else movie_row["id"]
    async with plex._lan_client() as c:
        prof, root = await profile_and_root(c, kind)
        if kind == "radarr":
            existing = await _get(c, kind, "/api/v3/movie", tmdbId=tmdb_id)
            if existing:
                m = existing[0]
                if not m.get("monitored"):
                    m["monitored"] = True
                    await c.put(f"{cfg(kind)['url']}/api/v3/movie/{m['id']}", json=m, headers=_h(kind))
                if not m.get("hasFile"):
                    await c.post(f"{cfg(kind)['url']}/api/v3/command", json={"name": "MoviesSearch", "movieIds": [m["id"]]},
                                 headers=_h(kind))
                return kind, m["id"], "Fanns redan i Radarr – sökning startad" if not m.get("hasFile") else "Finns redan i Radarr"
            look = await _get(c, kind, "/api/v3/movie/lookup/tmdb", tmdbId=tmdb_id)
            if isinstance(look, list):
                look = look[0] if look else None
            if not look:
                raise ArrError("Radarr hittade inte filmen.")
            body = {**look, "qualityProfileId": prof["id"], "rootFolderPath": root["path"], "monitored": True,
                    "minimumAvailability": "released", "addOptions": {"searchForMovie": True}}
            r = await c.post(f"{cfg(kind)['url']}/api/v3/movie", json=body, headers=_h(kind))
        else:
            tvdb = await _tvdb_id(tmdb_id)
            if not tvdb:
                raise ArrError("Serien saknar TVDB-id och kan inte läggas till i Sonarr.")
            existing = await _get(c, kind, "/api/v3/series", tvdbId=tvdb)
            existing = [x for x in existing if x.get("tvdbId") == tvdb]
            if existing:
                s = existing[0]
                if not s.get("monitored"):
                    s["monitored"] = True
                    await c.put(f"{cfg(kind)['url']}/api/v3/series/{s['id']}", json=s, headers=_h(kind))
                await c.post(f"{cfg(kind)['url']}/api/v3/command", json={"name": "SeriesSearch", "seriesId": s["id"]},
                             headers=_h(kind))
                return kind, s["id"], "Fanns redan i Sonarr – sökning startad"
            look = await _get(c, kind, "/api/v3/series/lookup", term=f"tvdb:{tvdb}")
            look = look[0] if look else None
            if not look:
                raise ArrError("Sonarr hittade inte serien.")
            body = {**look, "qualityProfileId": prof["id"], "rootFolderPath": root["path"], "monitored": True,
                    "seasonFolder": True,
                    "addOptions": {"monitor": "all", "searchForMissingEpisodes": True,
                                   "searchForCutoffUnmetEpisodes": False}}
            r = await c.post(f"{cfg(kind)['url']}/api/v3/series", json=body, headers=_h(kind))
        if r.status_code in (200, 201):
            return kind, r.json().get("id"), f"Tillagd i {name} – sökning startad"
        raise ArrError(f"{name} svarade {r.status_code}: {r.text[:200]}")


# ---------- Ta bort (avbryt en önskan som inte är klar) ----------

async def find_id(movie_row):
    """Radarr-/Sonarr-id för en titel (via TMDB- resp. TVDB-id), eller (kind, None)."""
    is_tv = (movie_row["media_type"] or "movie") == "tv"
    kind = "sonarr" if is_tv else "radarr"
    if not configured(kind):
        return kind, None
    tmdb_id = movie_row["id"] - db.TV_OFFSET if is_tv else movie_row["id"]
    async with plex._lan_client() as c:
        if kind == "radarr":
            found = await _get(c, kind, "/api/v3/movie", tmdbId=tmdb_id)
            found = [m for m in found or [] if m.get("tmdbId") == tmdb_id]
        else:
            tvdb = await _tvdb_id(tmdb_id)
            found = [m for m in (await _get(c, kind, "/api/v3/series", tvdbId=tvdb) if tvdb else []) or []
                     if m.get("tvdbId") == tvdb]
    return kind, (found[0]["id"] if found else None)


async def cancel(kind, arr_id):
    """Stoppar nedladdningen (tar bort ur kön och nedladdningsklienten) och tar bort titeln ur Radarr/Sonarr.
    Filer som redan finns raderas aldrig. Returnerar en text om vad som gjordes."""
    if not configured(kind) or not arr_id:
        return None
    base, h = cfg(kind)["url"], _h(kind)
    removed = 0
    async with plex._lan_client() as c:
        qp = {"movieId": arr_id} if kind == "radarr" else {"seriesId": arr_id}
        q = await c.get(f"{base}/api/v3/queue/details", params=qp, headers=h)
        for d in (q.json() if q.status_code == 200 else []) or []:
            if d.get("id") is None:
                continue
            r = await c.delete(f"{base}/api/v3/queue/{d['id']}",
                               params={"removeFromClient": "true", "blocklist": "false"}, headers=h)
            removed += r.status_code in (200, 204)
        path = "movie" if kind == "radarr" else "series"
        r = await c.delete(f"{base}/api/v3/{path}/{arr_id}",
                           params={"deleteFiles": "false", "addImportExclusion": "false"}, headers=h)
        if r.status_code not in (200, 204, 404):
            raise ArrError(f"{NAMES[kind]} svarade {r.status_code} när titeln skulle tas bort.")
    _cache.pop((kind, arr_id), None)
    return f"Borttagen ur {NAMES[kind]}" + (f", {removed} nedladdning{'ar' if removed != 1 else ''} stoppad{'e' if removed != 1 else ''}" if removed else "")


# ---------- Status ----------

_cache = {}   # (kind, arr_id) -> (tid, data)


async def status(kind, arr_id):
    """Status för en film/serie i Radarr/Sonarr (cachas 10 s):
    {exists, added, monitored, has_file, files, total, downloads: [köposter]}."""
    key = (kind, arr_id)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < 10:
        return hit[1]
    out = {"exists": False, "added": None, "monitored": False, "has_file": False, "files": 0, "total": 0,
           "downloads": [], "error": None}
    if not configured(kind) or not arr_id:
        out["error"] = f"{NAMES[kind]} är inte inställt"
        return out
    try:
        async with plex._lan_client() as c:
            path = "movie" if kind == "radarr" else "series"
            r = await c.get(f"{cfg(kind)['url']}/api/v3/{path}/{arr_id}", headers=_h(kind))
            if r.status_code == 404:
                _cache[key] = (time.time(), out)
                return out
            r.raise_for_status()
            item = r.json()
            out.update(exists=True, added=item.get("added"), monitored=bool(item.get("monitored")))
            if kind == "radarr":
                out["has_file"] = bool(item.get("hasFile"))
                out["files"], out["total"] = (1 if out["has_file"] else 0), 1
                qp = {"movieId": arr_id}
            else:
                st = item.get("statistics") or {}
                out["files"], out["total"] = st.get("episodeFileCount") or 0, st.get("episodeCount") or 0
                out["has_file"] = out["total"] > 0 and out["files"] >= out["total"]
                qp = {"seriesId": arr_id}
            q = await c.get(f"{cfg(kind)['url']}/api/v3/queue/details", params=qp, headers=_h(kind))
            if q.status_code == 200:
                for d in q.json() or []:
                    out["downloads"].append({"downloadId": d.get("downloadId"), "size": d.get("size"),
                                             "sizeLeft": d.get("sizeleft"), "timeLeft": d.get("timeleft"),
                                             "status": d.get("status"), "title": d.get("title"),
                                             "state": d.get("trackedDownloadState")})
    except (httpx.HTTPError, ValueError, ArrError) as ex:
        out["error"] = f"Kunde inte nå {NAMES[kind]}: {ex}"
    _cache[key] = (time.time(), out)
    return out


# ---------- Detaljer till Requests: historik, senaste sökning, fil och kvalitet ----------

_dcache = {}   # (kind, arr_id) -> (tid, data)


def _ts(iso):
    """ISO-tid (UTC) -> unix-tid."""
    if not iso:
        return None
    try:
        from datetime import datetime, timezone
        t = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        return int(t.timestamp())
    except ValueError:
        return None


_AUDIO = [(r"truehd[ ._-]?atmos|atmos[ ._-]?truehd", "TrueHD Atmos"), (r"truehd", "TrueHD"),
          (r"dts[ ._-]?hd[ ._-]?ma|dts[ ._-]?ma", "DTS-HD MA"), (r"dts[ ._-]?x\b", "DTS:X"), (r"\bdts\b", "DTS"),
          (r"ddp|dd\+|e[ ._-]?ac[ ._-]?3", "DDP"), (r"\bdd\b|\bac[ ._-]?3\b", "DD"), (r"\baac\b", "AAC"),
          (r"\bflac\b", "FLAC"), (r"\bopus\b", "Opus")]


def quality_text(resolution=None, title=None, audio=None, channels=None, video=None):
    """Kort kvalitet utan releasenamn: "2160p · DDP 5.1" (ljud från filens mediainfo, annars tolkat ur namnet)."""
    import re
    bits = []
    if resolution:
        bits.append(f"{resolution}p" if str(resolution).isdigit() else str(resolution))
    if video:
        v = str(video).upper().replace("X265", "HEVC").replace("H265", "HEVC").replace("X264", "H.264").replace("H264", "H.264")
        bits.append(v)
    aud = None
    if audio:
        a = str(audio).upper()
        aud = {"EAC3": "DDP", "E-AC-3": "DDP", "AC3": "DD", "DTS-HD MA": "DTS-HD MA", "TRUEHD": "TrueHD"}.get(a, a)
    elif title:
        low = str(title).lower()
        aud = next((name for pat, name in _AUDIO if re.search(pat, low)), None)
        if not channels:
            m = re.search(r"(?<!\d)([257])[ ._]([01])(?!\d)", low)
            channels = f"{m.group(1)}.{m.group(2)}" if m else None
    if aud:
        ch = channels
        if isinstance(ch, (int, float)):
            ch = {2: "2.0", 6: "5.1", 8: "7.1"}.get(int(ch), str(ch)) if ch > 2.5 or ch == 2 else str(ch)
        bits.append(aud + (f" {ch}" if ch else ""))
    return " · ".join(bits) or None


async def detail(kind, arr_id):
    """Allt Requests behöver om en titel (cachas 15 s):
    exists, added, has_file, files/total, downloads (kö), history (grabbed/failed/imported med tid),
    last_search, file {size, at, quality}, error."""
    key = (kind, arr_id)
    hit = _dcache.get(key)
    if hit and time.time() - hit[0] < 15:
        return hit[1]
    out = {"exists": False, "added": None, "has_file": False, "files": 0, "total": 0, "downloads": [],
           "history": [], "last_search": None, "file": None, "error": None, "monitored": False}
    if not configured(kind) or not arr_id:
        out["error"] = "not-configured"
        return out
    base, h = cfg(kind)["url"], _h(kind)
    try:
        async with plex._lan_client() as c:
            path = "movie" if kind == "radarr" else "series"
            r = await c.get(f"{base}/api/v3/{path}/{arr_id}", headers=h)
            if r.status_code == 404:
                _dcache[key] = (time.time(), out)
                return out
            r.raise_for_status()
            item = r.json()
            out.update(exists=True, added=_ts(item.get("added")), monitored=bool(item.get("monitored")),
                       last_search=_ts(item.get("lastSearchTime")))
            if kind == "radarr":
                out["has_file"] = bool(item.get("hasFile"))
                out["files"], out["total"] = (1 if out["has_file"] else 0), 1
                mf = item.get("movieFile") or {}
                if out["has_file"] and mf:
                    q = ((mf.get("quality") or {}).get("quality") or {})
                    mi = mf.get("mediaInfo") or {}
                    out["file"] = {"size": mf.get("size"), "at": _ts(mf.get("dateAdded")),
                                   "quality": quality_text(q.get("resolution"), None, mi.get("audioCodec"),
                                                           mi.get("audioChannels"), mi.get("videoCodec"))}
                qp = {"movieId": arr_id}
            else:
                st = item.get("statistics") or {}
                out["files"], out["total"] = st.get("episodeFileCount") or 0, st.get("episodeCount") or 0
                out["has_file"] = out["total"] > 0 and out["files"] >= out["total"]
                if st.get("sizeOnDisk"):
                    out["file"] = {"size": st.get("sizeOnDisk"), "at": None, "quality": None}
                qp = {"seriesId": arr_id}
            q = await c.get(f"{base}/api/v3/queue/details", params=qp, headers=h)
            if q.status_code == 200:
                for d in q.json() or []:
                    qq = ((d.get("quality") or {}).get("quality") or {})
                    out["downloads"].append({
                        "downloadId": d.get("downloadId"), "size": d.get("size"), "sizeLeft": d.get("sizeleft"),
                        "timeLeft": d.get("timeleft"), "status": d.get("status"),
                        "state": d.get("trackedDownloadState"), "tstatus": d.get("trackedDownloadStatus"),
                        "eta_at": _ts(d.get("estimatedCompletionTime")), "added": _ts(d.get("added")),
                        "quality": quality_text(qq.get("resolution"), d.get("title"))})
            hp = f"/api/v3/history/{'movie' if kind == 'radarr' else 'series'}"
            r = await c.get(f"{base}{hp}", params=qp, headers=h)
            if r.status_code == 200:
                rows = r.json()
                rows = rows.get("records", rows) if isinstance(rows, dict) else rows
                for e in rows or []:
                    ev = str(e.get("eventType") or "")
                    kindmap = {"grabbed": "grabbed", "downloadFailed": "failed", "downloadFolderImported": "imported",
                               "episodeFileImported": "imported", "movieFileImported": "imported"}
                    if ev not in kindmap:
                        continue
                    qq = ((e.get("quality") or {}).get("quality") or {})
                    data = e.get("data") or {}
                    out["history"].append({"kind": kindmap[ev], "at": _ts(e.get("date")),
                                           "quality": quality_text(qq.get("resolution"), e.get("sourceTitle")),
                                           "size": int(data["size"]) if str(data.get("size") or "").isdigit() else None})
                out["history"].sort(key=lambda x: x["at"] or 0)
    except (httpx.HTTPError, ValueError, ArrError) as ex:
        out["error"] = str(ex)
    _dcache[key] = (time.time(), out)
    return out


async def search(kind, arr_id):
    """Startar en ny sökning i bakgrunden."""
    if not configured(kind) or not arr_id:
        raise ArrError("search-unavailable")
    body = {"name": "MoviesSearch", "movieIds": [arr_id]} if kind == "radarr" else {"name": "SeriesSearch", "seriesId": arr_id}
    async with plex._lan_client() as c:
        r = await c.post(f"{cfg(kind)['url']}/api/v3/command", json=body, headers=_h(kind))
        if r.status_code >= 400:
            raise ArrError(f"search-failed {r.status_code}")
    _dcache.pop((kind, arr_id), None)
    _cache.pop((kind, arr_id), None)


# ---------- Menyn Nytt: titel som redan laddas ner i qBittorrent ----------

def _pick(results, year, imdb=None):
    """Bästa träffen i en sökning i Radarr/Sonarr: samma IMDb-id, annars samma år (±1), annars den första."""
    results = [x for x in (results or []) if isinstance(x, dict)]
    if imdb:
        hit = next((x for x in results if (x.get("imdbId") or "").lower() == imdb.lower()), None)
        if hit:
            return hit
    if year:
        hit = next((x for x in results if x.get("year") and abs(int(x["year"]) - int(year)) <= 1), None)
        if hit:
            return hit
    return results[0] if results else None


async def ensure_for_download(media, title, year=None, imdb=None):
    """Ser till att filmen finns i Radarr / serien i Sonarr så att de tar hand om nedladdningen som qBittorrent
    redan har startat (kategorin radarr/sonarr) och lägger in den i Plex. Ingen egen sökning startas, och för
    serier bevakas inga avsnitt – annars kunde Radarr/Sonarr hämta samma sak en gång till.
    Returnerar (kind, arr_id, detalj). Kastar ArrError vid fel."""
    kind = kind_for(media)
    name = NAMES[kind]
    if not configured(kind):
        raise ArrError(f"{name} är inte inställt.")
    base = cfg(kind)["url"]
    async with plex._lan_client() as c:
        if kind == "radarr":
            look = None
            if imdb:
                try:
                    look = await _get(c, kind, "/api/v3/movie/lookup/imdb", imdbId=imdb)
                except httpx.HTTPStatusError:
                    look = None
                if isinstance(look, list):
                    look = look[0] if look else None
            if not look:
                look = _pick(await _get(c, kind, "/api/v3/movie/lookup", term=f"{title} {year or ''}".strip()), year, imdb)
            if not look or not look.get("tmdbId"):
                raise ArrError(f"{name} hittade inte filmen \"{title}\".")
            existing = await _get(c, kind, "/api/v3/movie", tmdbId=look["tmdbId"])
            if existing:
                return kind, existing[0]["id"], f"Fanns redan i {name}"
            prof, root = await profile_and_root(c, kind)
            body = {**look, "qualityProfileId": prof["id"], "rootFolderPath": root["path"], "monitored": True,
                    "minimumAvailability": "released", "addOptions": {"searchForMovie": False}}
            r = await c.post(f"{base}/api/v3/movie", json=body, headers=_h(kind))
            label = f"{look.get('title')} ({look.get('year')})" if look.get("year") else look.get("title")
        else:
            res = []
            if imdb:
                try:
                    res = await _get(c, kind, "/api/v3/series/lookup", term=f"imdb:{imdb}")
                except httpx.HTTPStatusError:
                    res = []
            look = _pick(res, year, imdb) if res else None
            if not look:
                look = _pick(await _get(c, kind, "/api/v3/series/lookup", term=title), year, imdb)
            if not look or not look.get("tvdbId"):
                raise ArrError(f"{name} hittade inte serien \"{title}\".")
            existing = [x for x in await _get(c, kind, "/api/v3/series", tvdbId=look["tvdbId"])
                        if x.get("tvdbId") == look["tvdbId"]]
            if existing:
                return kind, existing[0]["id"], f"Fanns redan i {name}"
            prof, root = await profile_and_root(c, kind)
            body = {**look, "qualityProfileId": prof["id"], "rootFolderPath": root["path"], "monitored": True,
                    "seasonFolder": True,
                    "addOptions": {"monitor": "none", "searchForMissingEpisodes": False,
                                   "searchForCutoffUnmetEpisodes": False}}
            r = await c.post(f"{base}/api/v3/series", json=body, headers=_h(kind))
            label = look.get("title")
        if r.status_code in (200, 201):
            return kind, r.json().get("id"), f"Tillagd i {name}: {label}"
        if r.status_code == 400 and "already" in r.text.lower():
            return kind, None, f"Fanns redan i {name}"
        raise ArrError(f"{name} svarade {r.status_code}: {r.text[:200]}")
