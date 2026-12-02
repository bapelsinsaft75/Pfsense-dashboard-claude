"""Requests-sidan: önskningar med status steg för steg (Seerr -> nedladdning -> Plex).

Med Seerr konfigurerat hämtas önskningarna direkt från Seerr, så även sådant som önskats inne i Seerr syns.
Vanliga användare ser bara sina egna önskningar. Admin (Plex-serverns ägare) ser allas.
"""
import time

import httpx

from . import accounts, arr, config, db, plex, tmdb_import
from .serializers import poster_url

_cache = {}          # (user_id, show_all) -> (tid, data)
_titles = {}         # (media, tmdb_id) -> {title, year, poster_path}

SEERR_REQ = {1: "pending", 2: "approved", 3: "declined", 4: "failed", 5: "completed"}


def _local_id(media, tmdb_id):
    return db.TV_OFFSET + tmdb_id if media == "tv" else tmdb_id


async def _title(media, tmdb_id):
    """Titel och affisch: från databasen, annars direkt från TMDB (cachas)."""
    row = db.connect().execute("SELECT title, original_title, year, poster_path FROM movies WHERE id=?",
                               (_local_id(media, tmdb_id),)).fetchone()
    if row:
        return {"title": row["title"], "original_title": row["original_title"], "year": row["year"],
                "poster_path": row["poster_path"], "in_db": True}
    key = (media, tmdb_id)
    if key in _titles:
        return _titles[key]
    out = {"title": f"TMDB {tmdb_id}", "year": None, "poster_path": None, "in_db": False}
    if tmdb_import.configured():
        t = tmdb_import.Tmdb()
        try:
            d = await t.get(f"/{media}/{tmdb_id}", language=tmdb_import.LANGUAGE)
            if d:
                date = d.get("release_date") or d.get("first_air_date") or ""
                out = {"title": d.get("title") or d.get("name") or out["title"],
                       "year": int(date[:4]) if date[:4].isdigit() else None,
                       "poster_path": d.get("poster_path"), "in_db": False}
        finally:
            await t.close()
    _titles[key] = out
    return out


# ---------- qBittorrent (valfritt) ----------

_qbit = {}           # id -> {"sid", "at", "torrents", "fail_at"}

QBIT_STATES = {
    "downloading": "Laddar ner", "forcedDL": "Laddar ner", "metaDL": "Hämtar information om torrenten",
    "forcedMetaDL": "Hämtar information om torrenten", "stalledDL": "Står still, inga källor just nu",
    "pausedDL": "Pausad", "stoppedDL": "Pausad", "queuedDL": "I kö i qBittorrent",
    "checkingDL": "Kontrollerar filerna", "checkingResumeData": "Kontrollerar filerna", "allocating": "Förbereder disken",
    "moving": "Flyttar filerna", "error": "Fel i qBittorrent", "missingFiles": "Filer saknas",
    "uploading": "Klar", "stalledUP": "Klar", "pausedUP": "Klar", "stoppedUP": "Klar", "queuedUP": "Klar",
    "forcedUP": "Klar", "checkingUP": "Klar",
}


async def _qbit_one(q):
    """Torrents i en qBittorrent (hash -> info), cachas i 10 s. Vid fel: senaste kända listan."""
    st = _qbit.setdefault(q["id"], {"sid": None, "at": 0, "torrents": {}, "fail_at": 0})
    now = time.time()
    if now - st["at"] < 10 or now - st["fail_at"] < 60:
        return st["torrents"]
    url = q["url"]
    try:
        async with httpx.AsyncClient(timeout=8, verify=False) as c:
            if q["username"] and not st["sid"]:
                from . import conncheck
                ok, sid, _why = await conncheck.qbit_login(c, q)
                st["sid"] = (sid or {}) if ok else None
            r = await c.get(f"{url}/api/v2/torrents/info", cookies=st["sid"] or {}, headers={"Referer": url})
            if r.status_code == 403:                  # sessionen har gått ut: logga in igen nästa gång
                st["sid"] = None
                raise httpx.HTTPError("qBittorrent nekade (403)")
            r.raise_for_status()
            from . import conncheck as _cc
            name = _cc.qbit_name(q)
            st["torrents"] = {t["hash"].lower(): {**t, "_client": name} for t in r.json() if t.get("hash")}
            st["at"] = now
    except (httpx.HTTPError, ValueError) as ex:
        st["fail_at"] = now
        import logging
        logging.getLogger("requests").info("%s: %s", q["name"], ex)
    return st["torrents"]


async def _qbit_torrents():
    """Torrents från alla inställda qBittorrent (hash -> info med "_client" = vilken). Tomt om ingen är inställd."""
    import asyncio
    qs = [q for q in config.QBITTORRENTS if q["url"]]
    if not qs:
        return {}
    merged = {}
    for part in await asyncio.gather(*(_qbit_one(q) for q in qs)):
        merged.update(part)
    return merged


def _fmt_eta(seconds):
    if seconds is None or seconds < 0 or seconds >= 8640000:
        return None
    h, rest = divmod(int(seconds), 3600)
    m = rest // 60
    if h >= 24:
        return f"{h // 24} d {h % 24} h"
    return f"{h} h {m} min" if h else f"{max(m, 1)} min"


def _fmt_speed(bps):
    if not bps:
        return None
    mb = bps / 1_000_000
    return f"{mb:.1f} MB/s".replace(".", ",") if mb >= 1 else f"{bps / 1000:.0f} kB/s"


def _parse_timeleft(s):
    """Seerr/Radarr anger tid kvar som "hh:mm:ss" (ibland "d.hh:mm:ss")."""
    if not s or not isinstance(s, str):
        return None
    days = 0
    if "." in s.split(":")[0]:
        d, s = s.split(".", 1)
        days = int(d) if d.isdigit() else 0
    parts = [int(p) for p in s.split(":") if p.isdigit()]
    if len(parts) != 3:
        return None
    return days * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]


def _download_info(downloads, torrents):
    """Sammanställer nedladdningen: procent, hastighet, tid kvar, källor och läge (helst direkt från qBittorrent)."""
    if not downloads:
        return None
    size = sum(d.get("size") or 0 for d in downloads)
    left = sum(d.get("sizeLeft") or 0 for d in downloads)
    pct = round(100 * (size - left) / size) if size else None
    info = {"pct": pct, "speed": None, "eta": None, "seeds": None, "state": None, "source": "seerr", "client": None}
    hits = [torrents.get(str(d.get("downloadId") or "").lower()) for d in downloads]
    hits = [h for h in hits if h]
    if hits:
        total = sum(h.get("size") or 0 for h in hits)
        done = sum((h.get("size") or 0) * (h.get("progress") or 0) for h in hits)
        info.update(pct=round(100 * done / total) if total else pct, source="qbittorrent",
                    speed=sum(h.get("dlspeed") or 0 for h in hits),
                    eta=max(h.get("eta") or 0 for h in hits), seeds=sum(h.get("num_seeds") or 0 for h in hits),
                    state=hits[0].get("state"), client=hits[0].get("_client"))
    else:
        info["eta"] = max((_parse_timeleft(d.get("timeLeft")) or 0) for d in downloads) or None
        st = str(downloads[0].get("status") or "").lower()
        info["state"] = {"paused": "pausedDL", "queued": "queuedDL", "warning": "stalledDL",
                         "failed": "error", "completed": "uploading"}.get(st, "downloading")
    return info


def _norm(text):
    import re
    import unicodedata
    t = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", t.replace("&", " and ")).split())


def _find_torrent(torrents, titles, year, media):
    """Torrent i qBittorrent vars namn innehåller titeln (och året för filmer). Bästa träffen eller None."""
    best = None
    for t in torrents.values():
        if (t.get("progress") or 0) >= 1:
            continue
        name = " " + _norm(t.get("name")) + " "
        for title in titles:
            nt = _norm(title)
            if len(nt) < 2 or f" {nt} " not in name:
                continue
            if media == "movie" and year and str(year) not in name:
                continue
            if not best or t.get("added_on", 0) > best.get("added_on", 0):
                best = t
    return best


def _fmt_clock(seconds):
    """När nedladdningen beräknas vara klar, i svensk tid: "kl. 23:45" eller "i morgon kl. 07:10"."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("Europe/Stockholm")
    now = datetime.now(tz)
    t = now + timedelta(seconds=int(seconds))
    if t.date() == now.date():
        return f"kl. {t:%H:%M}"
    if t.date() == (now + timedelta(days=1)).date():
        return f"i morgon kl. {t:%H:%M}"
    return f"{t.day}/{t.month} kl. {t:%H:%M}"


def _download_text(info):
    """Rubrik (läge + procent) och rad med tid kvar, klockslag, hastighet och källor."""
    state = info["state"] or "downloading"
    label = QBIT_STATES.get(state, "Laddar ner")
    pct = info["pct"]
    if pct is None:
        head = label
    elif label == "Laddar ner":
        head = f"Laddar ner {pct} %"
    else:
        head = f"{pct} % – {label[0].lower() + label[1:]}"
    eta = info["eta"] if info["eta"] and 0 < info["eta"] < 8640000 else None
    paused = state in ("pausedDL", "stoppedDL", "queuedDL")
    bits = []
    if eta and not paused:
        bits.append(f"{_fmt_eta(eta)} kvar (klar {_fmt_clock(eta)})")
    elif not paused and state not in ("uploading",):
        bits.append("Tid kvar okänd")
    if state in ("downloading", "forcedDL") and _fmt_speed(info["speed"]):
        bits.append(_fmt_speed(info["speed"]))
    if info["seeds"] is not None:
        bits.append(f"{info['seeds']} källor")
    return head, " · ".join(bits) or None


def _fmt_when(iso):
    """ISO-tid från Seerr -> "24 nov 18:00" i svensk tid."""
    if not iso:
        return None
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        t = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        if t.tzinfo is None:
            from datetime import timezone
            t = t.replace(tzinfo=timezone.utc)
        t = t.astimezone(ZoneInfo("Europe/Stockholm"))
        months = "jan feb mar apr maj jun jul aug sep okt nov dec".split()
        return f"{t.day} {months[t.month - 1]} {t:%H:%M}"
    except (ValueError, KeyError):
        return None


def _stages(ctx):
    """Bygger stegen från önskan till Plex. state: done / current / todo / failed.

    ctx: mode, media (movie/tv), watchlist_at, auto, seerr_at, req_status, media_status, downloads, torrents, in_plex
    """
    st = []
    tool = "Sonarr" if ctx["media"] == "tv" else "Radarr"
    in_plex, mstatus, req = ctx["in_plex"], ctx.get("media_status"), ctx.get("req_status")
    available, partly = mstatus == 5, mstatus == 4
    in_seerr = ctx.get("seerr_at") is not None

    # 1. Plex-watchlist (eller direkt i Seerr)
    if ctx["mode"] == "watchlist" and (ctx.get("watchlist_at") or ctx.get("auto") or not in_seerr):
        st.append({"key": "watchlist", "label": "På din Plex-watchlist", "state": "done",
                   "detail": "Lagd " + _fmt_when(ctx["watchlist_at"]) if ctx.get("watchlist_at") and _fmt_when(ctx["watchlist_at"])
                   else "Seerr hämtade den från din watchlist"})
    elif in_seerr:
        st.append({"key": "sent", "label": "Önskad i Seerr", "state": "done", "detail": _fmt_when(ctx["seerr_at"])})

    # 2. Seerr har sett önskan (behövs inte när önskan gjordes direkt i Seerr)
    if (ctx["mode"] == "watchlist" or not in_seerr) and st[-1]["key"] == "watchlist":
        if in_seerr:
            st.append({"key": "seerr", "label": "Seerr har tagit emot önskan", "state": "done",
                       "detail": _fmt_when(ctx["seerr_at"])})
        elif in_plex:
            st.append({"key": "seerr", "label": "Seerr", "state": "done", "detail": "Behövdes inte – redan i Plex"})
        elif ctx.get("has_seerr"):
            st.append({"key": "seerr", "label": "Väntar på att Seerr hittar den", "state": "current",
                       "detail": "Seerr läser Plex-watchlistor med några minuters mellanrum"})
        else:
            st.append({"key": "plex", "label": "Uppe i Plex", "state": "done" if in_plex else "todo"})
            return st, "Uppe i Plex" if in_plex else "Lagd på din Plex-watchlist", None, None

    if not in_seerr:
        for key, label in (("approved", "Godkänd"), ("search", "Söker efter en nedladdning"),
                           ("download", "Laddas ner i qBittorrent"), ("plex", "Uppe i Plex")):
            st.append({"key": key, "label": label, "state": "done" if in_plex else "todo"})
        summary = "Uppe i Plex" if in_plex else st[1]["label"]
        return st, summary, None, None

    # 3. Godkänd
    if req == "declined":
        st.append({"key": "approved", "label": "Nekad i Seerr", "state": "failed"})
        return st, "Nekad i Seerr", None, None
    approved = req in ("approved", "completed") or mstatus in (3, 4, 5)
    st.append({"key": "approved", "label": "Godkänd" if approved else "Väntar på godkännande",
               "state": "done" if approved else "current",
               "detail": None if approved else "En administratör behöver godkänna önskan i Seerr"})
    if not approved:
        for key, label in (("search", "Söker efter en nedladdning"), ("download", "Laddas ner i qBittorrent"),
                           ("plex", "Uppe i Plex")):
            st.append({"key": key, "label": label, "state": "todo"})
        return st, "Väntar på godkännande", None, None

    # 4. Söker  5. Laddar ner
    info = _download_info(ctx.get("downloads") or [], ctx.get("torrents") or {})
    done_dl = available or partly or in_plex
    if req == "failed":
        st.append({"key": "search", "label": f"{tool} kunde inte hantera önskan", "state": "failed"})
        return st, "Misslyckades – se Seerr", None, None
    if done_dl or info:
        client = (info or {}).get("client") or "qBittorrent"
        st.append({"key": "search", "label": "Hittad", "state": "done",
                   "detail": f"{tool} hittade en nedladdning och skickade den till {client}"})
    else:
        st.append({"key": "search", "label": "Söker efter en nedladdning", "state": "current",
                   "detail": f"Seerr har skickat önskan till {tool}, som letar efter en release"})
    if done_dl:
        st.append({"key": "download", "label": "Nedladdad", "state": "done",
                   "detail": "Delvis – fler avsnitt kommer" if partly else None})
    elif info:
        head, detail = _download_text(info)
        bad = info["state"] in ("error", "missingFiles")
        st.append({"key": "download", "label": (info.get("client") or "qBittorrent") + ": " + head,
                   "state": "failed" if bad else "current",
                   "detail": detail, "progress": info["pct"]})
    else:
        st.append({"key": "download", "label": "Laddas ner i qBittorrent", "state": "todo"})

    # 6. Plex
    if in_plex:
        st.append({"key": "plex", "label": "Uppe i Plex", "state": "done"})
    elif available or partly:
        st.append({"key": "plex", "label": "Läggs in i Plex", "state": "current",
                   "detail": "Nedladdad och importerad – syns i Plex efter nästa biblioteksgenomsökning"})
    else:
        st.append({"key": "plex", "label": "Uppe i Plex", "state": "todo"})

    current = next((x for x in st if x["state"] in ("current", "failed")), None)
    summary = "Uppe i Plex" if in_plex else (current["label"] if current else st[-1]["label"])
    if current and current["key"] == "download" and current.get("detail"):
        summary = current["label"] + " · " + current["detail"].split(" · ")[0]
    return st, summary, (info or {}).get("pct"), info


def _arr_stages(r, st, torrents, in_plex):
    """Steg för önskningar som gått direkt till Radarr (film) eller Sonarr (serie)."""
    kind = r["backend"]
    name = arr.NAMES[kind]
    is_tv = kind == "sonarr"
    when = _fmt_when((r["created_at"] or "").replace(" ", "T") + "Z")
    steps = [{"key": "sent", "label": "Önskad", "state": "done", "detail": when}]
    if r["status"] == "failed":
        steps.append({"key": "arr", "label": f"Kunde inte läggas till i {name}", "state": "failed",
                      "detail": r["detail"]})
        return steps, f"Misslyckades: {r['detail'] or name}", None
    added_label = f"{name} har lagt till {'serien' if is_tv else 'filmen'}"
    if in_plex and (not st or not st["exists"]):
        steps += [{"key": "arr", "label": added_label, "state": "done"},
                  {"key": "download", "label": "Nedladdad", "state": "done"},
                  {"key": "plex", "label": "Uppe i Plex", "state": "done"}]
        return steps, "Uppe i Plex", None
    if st and st["error"]:
        steps.append({"key": "arr", "label": f"Kan inte nå {name} just nu", "state": "current", "detail": st["error"]})
        for key, label in (("search", "Söker efter en nedladdning"), ("download", "Laddas ner i qBittorrent"),
                           ("plex", "Uppe i Plex")):
            steps.append({"key": key, "label": label, "state": "todo"})
        return steps, f"Kan inte nå {name} just nu", None
    if not st or not st["exists"]:
        steps.append({"key": "arr", "label": f"Finns inte längre i {name}", "state": "failed",
                      "detail": "Den har tagits bort i " + name})
        return steps, f"Finns inte längre i {name}", None
    steps.append({"key": "arr", "label": added_label, "state": "done",
                  "detail": ("Lagd till " + _fmt_when(st["added"])) if _fmt_when(st["added"]) else None})

    info = _download_info(st["downloads"], torrents)
    partly = is_tv and st["files"] > 0 and not st["has_file"]
    done_dl = st["has_file"] or in_plex
    if done_dl or info or partly:
        client = (info or {}).get("client") or "qBittorrent"
        steps.append({"key": "search", "label": "Hittad", "state": "done",
                      "detail": f"{name} hittade en nedladdning och skickade den till {client}"})
    else:
        steps.append({"key": "search", "label": "Söker efter en nedladdning", "state": "current",
                      "detail": f"{name} letar efter en release – det kan ta en stund om den är ny eller ovanlig"})
    if done_dl:
        steps.append({"key": "download", "label": "Nedladdad", "state": "done",
                      "detail": f"{st['files']} av {st['total']} avsnitt" if is_tv and st["total"] else None})
    elif info:
        head, detail = _download_text(info)
        bad = info["state"] in ("error", "missingFiles")
        extra = f" · {st['files']} av {st['total']} avsnitt klara" if is_tv and st["total"] else ""
        steps.append({"key": "download", "label": (info.get("client") or "qBittorrent") + ": " + head,
                      "state": "failed" if bad else "current", "detail": (detail or "") + extra or None,
                      "progress": info["pct"]})
    elif partly:
        steps.append({"key": "download", "label": f"{st['files']} av {st['total']} avsnitt nedladdade",
                      "state": "current", "detail": "Sonarr söker efter resten av avsnitten",
                      "progress": round(100 * st["files"] / st["total"]) if st["total"] else None})
    else:
        steps.append({"key": "download", "label": "Laddas ner i qBittorrent", "state": "todo"})
    if in_plex:
        steps.append({"key": "plex", "label": "Uppe i Plex", "state": "done"})
    elif st["has_file"] or partly:
        steps.append({"key": "plex", "label": "Läggs in i Plex", "state": "current",
                      "detail": "Nedladdad och importerad – syns i Plex efter nästa biblioteksgenomsökning"})
    else:
        steps.append({"key": "plex", "label": "Uppe i Plex", "state": "todo"})
    current = next((x for x in steps if x["state"] in ("current", "failed")), None)
    summary = "Uppe i Plex" if in_plex else (current["label"] if current else steps[-1]["label"])
    if current and current["key"] == "download" and current.get("detail"):
        summary = current["label"] + " · " + current["detail"].split(" · ")[0]
    return steps, summary, (info or {}).get("pct")


async def _seerr_list(user_row, show_all):
    """Önskningar i Seerr: den inloggades egna, eller allas (bara admin)."""
    params = {"take": 100, "skip": 0, "sort": "added", "filter": "all"}
    async with plex._lan_client() as c:
        sid = await plex.seerr_user_id(c, user_row)
        if not show_all:
            if not sid:
                return None, "Ditt Plex-konto finns inte i Seerr."
            params["requestedBy"] = sid
        r = await c.get(f"{config.SEERR_URL}/api/v1/request", params=params, headers=plex._seerr_headers())
        r.raise_for_status()
        results = r.json().get("results", [])
    if not show_all:
        # Spärr ifall Seerr skulle ignorera filtret: visa aldrig någon annans önskningar
        results = [q for q in results if (q.get("requestedBy") or {}).get("id") == sid]
    for q in results:
        q["_mine"] = bool(sid) and (q.get("requestedBy") or {}).get("id") == sid
    return results, None


async def build(user_row, scope="mine"):
    # Bara admin får se allas önskningar
    show_all = bool(user_row["is_admin"]) and scope == "all"
    key = (user_row["id"], show_all)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < 15:
        return hit[1]

    conn = db.connect()
    plex_ids = {r[0] for r in conn.execute("SELECT tmdb_id FROM plex_library")}
    items, note = [], None

    mode = config.REQUEST_MODE
    # När önskan lades på watchlistan (lokalt sparad), per film/serie och användare
    wl_rows = conn.execute("SELECT user_id, movie_id, created_at FROM requests WHERE status IN ('watchlist','sent','available')"
                           + ("" if show_all else f" AND user_id={int(user_row['id'])}")).fetchall()
    watchlist_at = {r["movie_id"]: r["created_at"].replace(" ", "T") + "Z" for r in wl_rows if r["created_at"]}

    torrents = {}
    # E-postkonton (utom admin) har inget i Seerr: deras önskningar går via Radarr/Sonarr och visas nedan
    use_seerr = config.request_backend() == "seerr" and not (accounts.is_local(user_row) and not user_row["is_admin"])
    if use_seerr:
        try:
            results, note = await _seerr_list(user_row, show_all)
        except (httpx.HTTPError, ValueError) as ex:
            results, note = None, f"Kunde inte nå Seerr: {ex}"
        torrents = await _qbit_torrents() if any((q.get("media") or {}).get("status") in (2, 3)
                                                 for q in results or []) else {}
        for q in results or []:
            media = q.get("media") or {}
            mtype = "tv" if (q.get("type") or media.get("mediaType")) == "tv" else "movie"
            tmdb_id = media.get("tmdbId")
            if not tmdb_id:
                continue
            info = await _title(mtype, tmdb_id)
            lid = _local_id(mtype, tmdb_id)
            downloads = media.get("downloadStatus") or []
            if not downloads and torrents and media.get("status") in (2, 3) and SEERR_REQ.get(q.get("status")) == "approved":
                # Seerr har inte rapporterat nedladdningen än: leta upp torrenten i qBittorrent på titel och år
                hit = _find_torrent(torrents, [info.get("title"), info.get("original_title")], info.get("year"), mtype)
                if hit:
                    downloads = [{"downloadId": hit["hash"], "size": hit.get("size"),
                                  "sizeLeft": int((hit.get("size") or 0) * (1 - (hit.get("progress") or 0)))}]
            stages, summary, pct, dl = _stages({
                "mode": mode if mode == "watchlist" else "seerr", "media": mtype, "has_seerr": True,
                "watchlist_at": watchlist_at.get(lid), "auto": bool(q.get("isAutoRequest")),
                "seerr_at": q.get("createdAt") or "", "req_status": SEERR_REQ.get(q.get("status"), "pending"),
                "media_status": media.get("status"), "downloads": downloads,
                "torrents": torrents, "in_plex": lid in plex_ids})
            who = q.get("requestedBy") or {}
            items.append({
                "id": f"seerr-{q.get('id')}", "source": "seerr", "media_type": mtype,
                "title": info["title"], "year": info["year"],
                "poster_url": poster_url(info["poster_path"], "w185"),
                "url": f"/movies/{lid}" if info["in_db"] else None,
                # Länken till Seerr (en intern adress) visas bara för administratörer
                "seerr_url": f"{config.SEERR_URL}/{mtype}/{tmdb_id}" if user_row["is_admin"] else None,
                "requested_by": who.get("displayName") or who.get("plexUsername") or who.get("email"),
                "created_at": q.get("createdAt"), "stages": stages, "summary": summary, "progress": pct,
                "download": dl,
                "seasons": len(q.get("seasons") or []) or None, "mine": q.get("_mine", False),
                "deletable": bool(user_row["is_admin"]) or bool(q.get("_mine")), "movie_id": lid,
            })
        # Lokala önskningar som Seerr inte (ännu) har: misslyckade och sådana som ligger på Plex-watchlist
        local_where = "((r.seerr_id IS NULL AND r.status IN ('failed','watchlist')) OR r.backend IN ('radarr','sonarr'))"
    else:
        local_where = "1=1"
    seerr_keys = {(i["media_type"], i["title"]) for i in items}
    seerr_lids = {int(i["url"].rsplit("/", 1)[1]) for i in items if i.get("url")}

    where = local_where + ("" if show_all else f" AND r.user_id={int(user_row['id'])}")
    rows = conn.execute(f"""SELECT r.*, u.username, m.title, m.year, m.poster_path, m.media_type mt FROM requests r
            JOIN users u ON u.id=r.user_id JOIN movies m ON m.id=r.movie_id WHERE {where}
            ORDER BY r.created_at DESC""").fetchall()
    if not torrents and any(r["backend"] in ("radarr", "sonarr") and r["status"] != "failed" for r in rows):
        torrents = await _qbit_torrents()
    for r in rows:
        in_plex = r["movie_id"] in plex_ids
        if r["backend"] not in ("radarr", "sonarr") and \
                (r["movie_id"] in seerr_lids or ((r["mt"] or "movie"), r["title"]) in seerr_keys):
            continue   # Seerr har redan önskan – visas via Seerr ovan
        pct = None
        if r["backend"] in ("radarr", "sonarr"):
            st = await arr.status(r["backend"], r["arr_id"]) if r["status"] != "failed" else None
            stages, summary, pct = _arr_stages(r, st, torrents, in_plex)
        elif r["status"] == "watchlist":
            stages, summary, _, _ = _stages({
                "mode": "watchlist", "media": r["mt"] or "movie", "has_seerr": config.request_backend() == "seerr",
                "watchlist_at": (r["created_at"] or "").replace(" ", "T") + "Z", "seerr_at": None,
                "in_plex": in_plex})
        elif r["status"] == "failed":
            stages = [{"key": "sent", "label": "Kunde inte skickas", "state": "failed"}]
            summary = r["detail"] or "Misslyckades"
        else:
            stages = [{"key": "sent", "label": "Sparad", "state": "done"},
                      {"key": "plex", "label": "Uppe i Plex", "state": "done" if in_plex else "todo"}]
            summary = "Uppe i Plex" if in_plex else (r["detail"] or "Väntar")
        items.append({
            "id": f"local-{r['id']}", "local_id": r["id"], "source": "local", "media_type": r["mt"] or "movie",
            "title": r["title"], "year": r["year"], "poster_url": poster_url(r["poster_path"], "w185"),
            "url": f"/movies/{r['movie_id']}", "seerr_url": None, "requested_by": r["username"],
            "created_at": r["created_at"], "stages": stages, "summary": summary, "progress": pct,
            "mine": r["user_id"] == user_row["id"], "via": arr.NAMES.get(r["backend"]),
            "deletable": bool(user_row["is_admin"]) or r["user_id"] == user_row["id"], "movie_id": r["movie_id"],
        })
    for it in items:
        st = it.get("stages") or []
        it["failed"] = any(s.get("state") == "failed" for s in st)
        it["done"] = bool(st) and not it["failed"] and st[-1].get("state") == "done"
    items.sort(key=lambda i: str(i.get("created_at") or ""), reverse=True)
    data = {"items": items, "note": note, "backend": config.request_backend(),
            "flow": "arr" if accounts.is_local(user_row) and not user_row["is_admin"] else "plex",
            "is_admin": bool(user_row["is_admin"]), "scope": "all" if show_all else "mine"}
    _cache[key] = (time.time(), data)
    return data


def invalidate():
    _cache.clear()


async def seerr_request(user_row, seerr_id):
    """En Seerr-önskan (ur listan med allas önskningar), med _mine satt för user_row. None om den inte finns."""
    results, _ = await _seerr_list(user_row, True)
    sid = None
    async with plex._lan_client() as c:
        sid = await plex.seerr_user_id(c, user_row)
    for q in results or []:
        if str(q.get("id")) == str(seerr_id):
            q["_mine"] = bool(sid) and (q.get("requestedBy") or {}).get("id") == sid
            return q, results
    return None, results
